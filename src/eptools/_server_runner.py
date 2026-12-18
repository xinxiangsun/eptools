#!/usr/bin/env python3
"""Python-3.6-compatible remote runner deployed as a standalone file."""

from __future__ import print_function

import argparse
import csv
import datetime
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


STATES = {
    "queued", "staging", "awaiting_captcha", "downloading", "running",
    "needs_review", "completed", "failed", "cancelled",
}


def utc_now_iso():
    # datetime.UTC is a 3.11+ alias of timezone.utc; this runner must stay
    # 3.6-compatible, and now(timezone.utc) is the documented replacement
    # for the utcnow() deprecation (3.12+). Works on Python 3.2 through 3.14+.
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def read_json(path):
    with open(path, "r") as handle:
        return json.load(handle)


def write_json(path, value, mode=None):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    temporary = path + ".tmp.%s" % os.getpid()
    with open(temporary, "w") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
    if mode is not None:
        os.chmod(temporary, mode)
    os.rename(temporary, path)


def safe_component(value, field):
    # request.json fields must never contribute "..", separators or absolute
    # paths to filesystem writes; treat them as untrusted on a shared server.
    text = str(value)
    if not text or text in (".", "..") or "/" in text or "\\" in text or "\x00" in text:
        raise ValueError("Unsafe path component in %s: %r" % (field, text))
    return text


def within(base, *parts):
    target = os.path.join(base, *parts)
    real_base = os.path.realpath(base)
    real_target = os.path.realpath(target)
    if real_target != real_base and not real_target.startswith(real_base + os.sep):
        raise ValueError("Refusing to touch path outside %s: %s" % (base, target))
    return target


def update_status(job_dir, state, stage=None, message=None, **extra):
    if state not in STATES:
        raise ValueError("Unknown state: %s" % state)
    path = os.path.join(job_dir, "status.json")
    value = read_json(path) if os.path.isfile(path) else {}
    value.update({
        "job_id": read_json(os.path.join(job_dir, "request.json"))["job_id"],
        "state": state,
        "stage": stage,
        "updated_at": utc_now_iso(),
    })
    for key in ("message", "review_type", "error_type", "challenge_id"):
        value.pop(key, None)
    if message is not None:
        value["message"] = message
    value.update(extra)
    write_json(path, value, 0o600)


def run_logged(command, cwd, log_path, env=None):
    parent = os.path.dirname(log_path)
    if not os.path.isdir(parent):
        os.makedirs(parent)
    with open(log_path, "a") as log:
        log.write("\n[%s] command: %s\n" % (utc_now_iso(), " ".join(command)))
        log.flush()
        result = subprocess.call(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, env=env)
    if result != 0:
        raise RuntimeError("Command failed with exit code %s; see %s" % (result, log_path))


def copy_pipeline(source, destination):
    if os.path.isdir(destination):
        return
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(".git", "results", "data", "__pycache__", "*.pyc"))
    # Some instrument tools write temporary files in the current directory.
    os.chmod(destination, 0o700)


def run_wxt(job_dir, request, resume):
    source = request["source"]
    name = safe_component(source.get("name"), "source.name")
    work = os.path.join(job_dir, "work")
    pipeline = os.path.join(work, "pipeline")
    artifacts = os.path.join(job_dir, "artifacts")
    copy_pipeline(request["deployment"]["pipeline_root"], pipeline)
    if not os.path.isdir(artifacts):
        os.makedirs(artifacts)
    if os.path.isfile(os.path.join(pipeline, "wxt_pipeline", "remote.py")):
        return run_wxt_beta(job_dir, request, resume, pipeline, work, artifacts, name)
    require_legacy_options(request)

    catalog = os.path.join(work, "source.csv")
    observations = ordered_wxt_observations(source)
    with open(catalog, "w") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "name", "obs_id", "cmos_id", "ra", "dec", "pos_error", "T0_GCN",
            "GRB", "GBM_cover", "nH_Galactic", "auto_obs", "z",
        ])
        writer.writeheader()
        writer.writerow({
            "name": name,
            "obs_id": repr([item["obs_id"] for item in observations]),
            "cmos_id": repr([item["cmos_id"] for item in observations]),
            "ra": source["ra"], "dec": source["dec"],
            "pos_error": source.get("position_error"), "T0_GCN": source["t0"],
            "GRB": None if source.get("is_grb") is None else int(bool(source["is_grb"])),
            "GBM_cover": None if source.get("gbm_cover") is None else int(bool(source["gbm_cover"])),
            "nH_Galactic": source.get("nh_galactic"),
            "auto_obs": int(bool(source.get("auto_obs"))), "z": source.get("redshift"),
        })

    with open(os.path.join(pipeline, "config.json"), "r") as handle:
        config = json.load(handle)
    # EFXT WXT analysis appends relative paths directly to results_dir.
    config["paths"]["results_dir"] = os.path.join(artifacts, "results", "")
    config["paths"]["data_csv"] = catalog
    config["execution"]["num_procs"] = 1
    config["execution"]["max_procs_rerun"] = 1
    review = bool(request.get("options", {}).get("review_regions")) and not resume
    config["region"]["to_check_images"] = review
    config_path = os.path.join(work, "wxt.config.json")
    write_json(config_path, config, 0o600)

    if resume:
        review_file = find_review_file(job_dir)
        if review_file:
            destination = within(artifacts, "results", "user_back_regions", name + "_back_user.reg")
            ensure_parent(destination)
            shutil.copy2(review_file, destination)

    update_status(job_dir, "running", "wxt_pipeline")
    clobber = " --clobber" if request.get("options", {}).get("clobber") else ""
    init_script = request.get("deployment", {}).get("wxt_init_script")
    if not init_script or not os.path.isfile(init_script):
        raise RuntimeError("Shared WXT initialization script is unavailable: %s" % init_script)
    python_site = os.path.join(os.path.dirname(os.path.dirname(init_script)), "python")
    script = (
        "source {init_script} >/dev/null && cd {pipeline} && "
        "export PYTHONPATH={python_site}${{PYTHONPATH:+:$PYTHONPATH}} && "
        "python3 run_pipeline.py -n {name} -c {config}{clobber} && "
        "python3 run_analysis.py -n {name} -c {config}"
    ).format(
        init_script=shell_quote(init_script), python_site=shell_quote(python_site),
        pipeline=shell_quote(pipeline), name=shell_quote(name),
        config=shell_quote(config_path), clobber=clobber,
    )
    run_logged(["bash", "-lc", script], pipeline, os.path.join(job_dir, "logs", "wxt.log"))
    if review:
        create_manifest(job_dir, request)
        update_status(job_dir, "needs_review", "wxt_regions", "Upload the selected DS9 background region and resume.")
        return False
    return True


def ordered_wxt_observations(source, legacy=True):
    observations = list(source["observations"])
    if not source.get("auto_obs"):
        return observations
    pre = [item for item in observations if item.get("role") in ("pre_pointed", "pre_slew")]
    post = [item for item in observations if item.get("role") in ("post_pointed", "post_slew")]
    if not pre or not post or len(pre) + len(post) != len(observations):
        raise ValueError("WXT auto_obs requires explicit pre- and post-pointed observations")
    by_cmos = dict((item["cmos_id"], item) for item in post)
    if legacy and (set(by_cmos) != {"14", "37"} or len(post) != 2):
        raise ValueError(
            "Legacy WXT auto_obs requires pre-pointed entries plus "
            "post-pointed CMOS14 and CMOS37"
        )
    if len(set(item["obs_id"] for item in pre)) != 1:
        raise ValueError("All pre-pointed entries must share one obs_id")
    if len(set(item["obs_id"] for item in post)) != 1:
        raise ValueError("All post-pointed entries must share one obs_id")
    return pre + ([by_cmos["14"], by_cmos["37"]] if legacy else post)


def docker_command(job_dir, image, command, beta=False):
    uid = str(os.getuid())
    gid = str(os.getgid())
    caldb_version = "v1.30" if image.endswith(":v1.30") else "v2.0"
    shell_mode = "-lc" if caldb_version == "v1.30" else "-c"
    container_home = "/job/work/home"
    container_workdir = container_home + "/eptatools"
    pipeline_mount = os.path.join(job_dir, "work", "pipeline") + ":" + container_workdir
    return [
        "docker", "run", "--rm", "--user", uid + ":" + gid,
        "-e", "HOME=" + container_home, "-e", "MPLCONFIGDIR=/job/work/matplotlib",
        "-e", "XSEL_HISTORY_DIR=" + container_home, "-e", "PYTHONUNBUFFERED=1",
        "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "OPENBLAS_NUM_THREADS=1", "-e", "OMP_NUM_THREADS=1",
        *([] if beta else ["-e", "FXT_CONFIG=/job/work/fxt.config.json", "-v", "/NFS/fxtdata:/root/fxtdata"]),
        "-e", "HEADASNOQUERY=1", "-e", "HEADASPROMPT=/dev/null",
        "-v", job_dir + ":/job",
        "-v", pipeline_mount,
        "--mount", "type=bind,src=/NFS/CALDB/FXT_CALDB_%s,dst=/caldb,readonly" % caldb_version,
        "-w", container_workdir, image, "bash", shell_mode, command,
    ]


def run_fxt(job_dir, request, resume):
    source = request["source"]
    name = safe_component(source.get("name"), "source.name")
    options = request.get("options", {})
    image = request["deployment"].get("image_id") or options.get("fxt_image", "ep-fxt-pipeline:v2.0")
    work = os.path.join(job_dir, "work")
    pipeline = os.path.join(work, "pipeline")
    artifacts = os.path.join(job_dir, "artifacts")
    copy_pipeline(request["deployment"]["pipeline_root"], pipeline)
    for path in (artifacts, os.path.join(work, "home"), os.path.join(work, "matplotlib")):
        if not os.path.isdir(path):
            os.makedirs(path)
    if os.path.isfile(os.path.join(pipeline, "fxt_pipeline", "remote.py")):
        return run_fxt_beta(job_dir, request, resume, pipeline, work, artifacts, name, image)
    require_legacy_options(request)

    sources_csv = os.path.join(work, "sources_info.csv")
    with open(sources_csv, "w") as handle:
        writer = csv.DictWriter(handle, fieldnames=["name", "best_ra", "best_dec", "T0", "nH_Galactic", "z", "auto_obs"])
        writer.writeheader()
        writer.writerow({
            "name": name, "best_ra": source["ra"], "best_dec": source["dec"],
            "T0": source["t0"], "nH_Galactic": source.get("nh_galactic"),
            "z": source.get("redshift"), "auto_obs": int(bool(source.get("auto_obs"))),
        })

    base_config = read_json(os.path.join(pipeline, "config.json"))
    base_config["common"]["SOURCES_CSV"] = "/job/work/sources_info.csv"
    base_config["common"]["DATA_ROOT"] = "/job/artifacts/data"
    secrets_path = os.path.join(job_dir, "private", "secrets.json")
    if not resume:
        secrets = read_json(secrets_path)
        base_config["download_level1"]["EP_USERNAME"] = secrets["ep_username"]
        base_config["download_level1"]["EP_PASSWORD"] = secrets["ep_password"]
    config_path = os.path.join(work, "fxt.config.json")
    write_json(config_path, base_config, 0o600)

    if resume:
        review_file = find_review_file(job_dir)
        if review_file:
            shutil.copy2(review_file, os.path.join(pipeline, "obs_with_bright_source.csv"))
        stages = [
            "get_regions_bright.py", "run_round2_bright.py", "get_ctrt_lc.py",
            "get_pha.py", "fit_all.py", "get_flux_lc.py",
        ]
    else:
        update_status(job_dir, "downloading", "fxt_download")
        wrapper = os.path.join(work, "fxt_download_wrapper.py")
        write_download_wrapper(wrapper)
        run_logged(
            docker_command(job_dir, image, "python /job/work/fxt_download_wrapper.py -n %s" % shell_quote(name)),
            pipeline, os.path.join(job_dir, "logs", "fxt-download.log"),
        )
        redact_and_remove_secrets(config_path, secrets_path)
        stages = [
            "run_round1.py", "get_regions.py", "run_round2.py", "check_pileup.py",
            "get_regions_bright.py", "run_round2_bright.py", "get_ctrt_lc.py",
            "get_pha.py", "fit_all.py", "get_flux_lc.py",
        ]

    for script in stages:
        label = os.path.splitext(script)[0]
        update_status(job_dir, "running", label)
        command = "python %s -n %s" % (shell_quote(script), shell_quote(name))
        run_logged(
            docker_command(job_dir, image, command), pipeline,
            os.path.join(job_dir, "logs", "fxt-%s.log" % label),
        )
        if script == "run_round1.py":
            round1 = Path(artifacts, "data", "l21", name)
            if not any(
                any(path.is_file() and path.stat().st_size for path in obs.glob("*.img"))
                and any(path.is_file() and path.stat().st_size for path in obs.glob("*.expo")
                        if "without_vign" not in path.name)
                for obs in round1.glob("*") if obs.is_dir()
            ):
                raise RuntimeError(
                    "FXT run_round1 produced no observation with an image and a vignetted exposure map; "
                    "see logs/fxt-run_round1.log"
                )
        if script == "check_pileup.py" and should_pause_for_pileup(pipeline, options):
            copy_review_artifacts(pipeline, artifacts)
            create_manifest(job_dir, request)
            update_status(job_dir, "needs_review", "fxt_pileup", "Review obs_with_bright_source.csv and resume.")
            return False
    return True


def require_legacy_options(request):
    options = request.get("options", {})
    if options.get("config_overrides") or options.get("stage", "all") != "all":
        raise ValueError("This deployed pipeline needs an EFXT beta snapshot for configuration overrides or named stages")


def beta_config(request, reserved):
    config = request.get("options", {}).get("config_overrides", {})
    if not isinstance(config, dict) or any(not isinstance(section, dict) for section in config.values()):
        raise ValueError("config_overrides must map section names to objects")
    for section, keys in reserved.items():
        for key in keys:
            if key in config.get(section, {}):
                raise ValueError("Set %s.%s through the job interface or deployment" % (section, key))
    return {section: dict(settings) for section, settings in config.items()}


def beta_source(source, name):
    return {
        "name": name, "ra_deg": source["ra"], "dec_deg": source["dec"],
        "trigger_time": source["t0"], "nh_galactic_1e22": source.get("nh_galactic"),
        "redshift": source.get("redshift"),
    }


def beta_result(job_dir, request, path, artifacts, name, review_stage):
    result = read_json(path)
    if result.get("schema_version") != 1 or name not in result.get("sources", {}):
        raise ValueError("Invalid EFXT beta result for %s" % name)
    write_json(os.path.join(artifacts, "beta-result.json"), result, 0o600)
    pipeline = request["pipeline"]
    state = result.get("state")
    entry = result["sources"][name]
    if state == "failed" or entry.get("status") == "failed":
        raise RuntimeError("%s %s failed: %s" % (
            pipeline.upper(), entry.get("failed_stage") or "pipeline",
            entry.get("error") or "see the job log",
        ))
    if state == "needs_review" and entry.get("status") == "needs_review":
        message = (
            "Review the background image, then resume with an optional DS9 region file."
            if pipeline == "wxt" else
            "Review beta-result.json and the pile-up plots, then call resume() to approve."
        )
        create_manifest(job_dir, request)
        update_status(job_dir, "needs_review", review_stage, message,
                      review_type="saved_pileup" if pipeline == "fxt" else "ds9_region")
        return False
    if state == "completed" and entry.get("status") == "success":
        products = entry.get("products", {})
        if pipeline == "wxt":
            required = [products.get("lightcurve"), products.get("summary")]
        else:
            required = [next((p for p in products.get(stage, []) if p.endswith(suffix)), None)
                        for stage, suffix in (("get_ctrt_lc", ".npz"), ("fit_all", ".csv"), ("get_flux_lc", ".npz"))]
        for product in required:
            if not product:
                raise RuntimeError("%s result is missing required products" % pipeline.upper())
            if pipeline == "fxt":
                if not product.startswith("/job/artifacts/"):
                    raise ValueError("FXT product outside this job's artifacts")
                product = product[len("/job/artifacts/"):]
            filename = within(artifacts, product)
            if not os.path.isfile(filename) or not os.path.getsize(filename):
                raise RuntimeError("Missing or empty pipeline product: %s" % product)
        return True
    raise ValueError("Unexpected EFXT beta result state: %s" % state)


def run_wxt_beta(job_dir, request, resume, pipeline, work, artifacts, name):
    options = request.get("options", {})
    if options.get("stage", "all") != "all":
        raise ValueError("Submit a complete WXT job; resume uses the job's existing reduction products")
    config = beta_config(request, {"paths": ("results_dir",)})
    config.setdefault("paths", {})["results_dir"] = within(artifacts, "results")
    config.setdefault("pipeline", {}).setdefault("clobber", bool(options.get("clobber")))
    region = config.setdefault("region", {})
    if resume:
        previous = read_json(os.path.join(artifacts, "beta-result.json"))
        if previous.get("state") != "needs_review":
            raise ValueError("WXT beta job is not awaiting region review")
        review_file = find_review_file(job_dir)
        if review_file:
            destination = within(artifacts, "results", "user_back_regions", name + "_back_user.reg")
            ensure_parent(destination)
            shutil.copy2(review_file, destination)
        region["to_check_images"] = False
        region["save_current_back"] = False
    elif options.get("review_regions") or region.get("to_check_images") is True:
        region["to_check_images"] = True
        region["save_current_back"] = True

    source = request["source"]
    observations = ordered_wxt_observations(source, legacy=False)
    native = beta_source(source, name)
    native.update({
        "observations": [[item["obs_id"], item["cmos_id"]] for item in observations],
        "auto_obs": bool(source.get("auto_obs")),
        "grb": source.get("is_grb"), "gbm_cover": source.get("gbm_cover"),
    })
    config_path = os.path.join(work, "wxt.beta.json")
    result_path = os.path.join(work, "wxt.beta.result.json")
    write_json(config_path, {
        "schema_version": 1, "source": native, "config": config,
        "stage": "analyze" if resume else "all",
    }, 0o600)
    if os.path.isfile(result_path):
        os.remove(result_path)

    init_script = request["deployment"].get("wxt_init_script")
    if not init_script or not os.path.isfile(init_script):
        raise RuntimeError("Shared WXT initialization script is unavailable: %s" % init_script)
    python_executable = request["deployment"].get("wxt_python") or "python3"
    version_check = (
        "import sys; print(sys.executable, sys.version); "
        "sys.version_info >= (3, 10) or sys.exit('EFXT beta requires Python >=3.10'); "
        "import astropy, matplotlib, numpy, pandas, pyregion, regions, scipy, shapely"
    )
    env = os.environ.copy()
    for key, subdir in (("HOME", "home"), ("MPLCONFIGDIR", "matplotlib"),
                        ("XDG_CACHE_HOME", "cache"), ("XSEL_HISTORY_DIR", "history")):
        env[key] = within(work, subdir)
        os.makedirs(env[key], mode=0o700, exist_ok=True)
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
               PYTHONUTF8="1", PYTHONIOENCODING="utf-8", MPLBACKEND="Agg",
               OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
               HEADASNOQUERY="1", HEADASPROMPT="/dev/null")
    # WXTDAS sends the full outdir to XSELECT. Its save command can truncate
    # paths inside a UUID job. Use "." only when it names that same directory.
    tool_dir = within(work, "bin")
    os.makedirs(tool_dir, mode=0o700, exist_ok=True)
    wrapper = Path(tool_dir, "wxtproducts")
    wrapper.write_text('''#!/bin/bash
args=("$@")
for i in "${!args[@]}"; do
    if [[ ${args[i]} == outdir=* && ${args[i]#outdir=} -ef . ]]; then
        args[i]=outdir=.
    fi
done
exec "$HEADAS/bin/wxtproducts" "${args[@]}"
''')
    wrapper.chmod(0o700)
    # WXTDAS wxtdetect invokes python3 by name in its own subprocess.
    python_dir = os.path.dirname(python_executable)
    path_prefix = os.pathsep.join(filter(None, (tool_dir, python_dir)))
    script = (
        "source {init_script} >/dev/null && cd {pipeline} && "
        "export PATH={path_prefix}:$PATH && "
        "{python} -c {version_check} && {python} -m wxt_pipeline.remote {request} {result}"
    ).format(
        init_script=shell_quote(init_script), pipeline=shell_quote(pipeline),
        python=shell_quote(python_executable), path_prefix=shell_quote(path_prefix),
        version_check=shell_quote(version_check), request=shell_quote(config_path),
        result=shell_quote(result_path),
    )
    if os.path.isfile(os.path.join(pipeline, "defaults.json")):
        snapshot = within(artifacts, "provenance", "config.json")
        script += " --save-config " + shell_quote(snapshot)
    update_status(job_dir, "running", "wxt_pipeline")
    # XSELECT 2.4f fails during initialization with long user PFILES paths.
    # EFXT allocates its own per-worker directories below TMPDIR.
    with tempfile.TemporaryDirectory(prefix=".wxt-", dir=os.path.dirname(job_dir)) as scratch:
        env["TMPDIR"] = scratch
        run_logged(["bash", "-c", script], pipeline, os.path.join(job_dir, "logs", "wxt.log"), env)
    return beta_result(job_dir, request, result_path, artifacts, name, "wxt_regions")


def run_fxt_beta(job_dir, request, resume, pipeline, work, artifacts, name, image):
    secrets_path = os.path.join(job_dir, "private", "secrets.json")
    options = request.get("options", {})
    if resume:
        if find_review_file(job_dir):
            raise ValueError("EFXT beta pile-up review approves its saved recommendations; call resume() without a review file")
        previous = read_json(os.path.join(artifacts, "beta-result.json"))
        if previous.get("state") != "needs_review":
            raise ValueError("FXT beta job is not awaiting pile-up review")
        review = (previous.get("review") or {}).get("path", "")
        review_dir = "/job/artifacts/data/pileup_review"
        if os.path.dirname(review) != review_dir or not review.endswith(".json"):
            raise ValueError("FXT beta review path is not under this job's pile-up review directory")
        if not os.path.isfile(within(artifacts, "data", "pileup_review", os.path.basename(review))):
            raise FileNotFoundError("FXT beta review record is missing")
        payload = {"schema_version": 1, "resume_review": review}
    else:
        config = beta_config(request, {
            "common": ("data_root",),
            "download": ("ep_username", "ep_password", "python"),
            "pipeline": ("pause_after_pileup", "downloaded"),
        })
        config.setdefault("common", {})["data_root"] = "/job/artifacts/data"
        native = beta_source(request["source"], name)
        if options.get("stage", "all") != "all":
            raise ValueError("Submit a complete FXT job; resume uses the saved pile-up review")
        if native["nh_galactic_1e22"] is None:
            raise ValueError("FXT beta spectral fitting requires nh_galactic (10^22 cm^-2)")
        payload = {
            "schema_version": 1, "source": native, "config": config, "stage": "all",
            "review_pileup": options.get("review_pileup", "if_bright"),
        }

    config_path = os.path.join(work, "fxt.beta.json")
    result_path = os.path.join(work, "fxt.beta.result.json")
    wrapper = os.path.join(work, "fxt_beta_wrapper.py")
    write_json(config_path, payload, 0o600)
    if os.path.isfile(result_path):
        os.remove(result_path)
    write_download_wrapper(wrapper, beta=True)
    update_status(job_dir, "running", "fxt_pipeline")
    try:
        run_logged(
            docker_command(job_dir, image, "python /job/work/fxt_beta_wrapper.py", beta=True),
            pipeline, os.path.join(job_dir, "logs", "fxt.log"),
        )
    finally:
        if os.path.isfile(secrets_path):
            os.remove(secrets_path)
    return beta_result(job_dir, request, result_path, artifacts, name, "fxt_pileup")


def write_download_wrapper(path, beta=False):
    content = r'''from __future__ import print_function
import builtins
import hashlib
import json
import os
import runpy
import sys
import time

JOB = "/job"
PIPELINE = os.getcwd()

import shutil
import uuid

CAPTCHA_TIMEOUT = 300


def write_status(state, stage, **extra):
    status_path = os.path.join(JOB, "status.json")
    with open(status_path) as handle:
        value = json.load(handle)
    previous = value["state"], value["stage"]
    value.update({"state": state, "stage": stage, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    value.pop("challenge_id", None)
    value.pop("message", None)
    value.update(extra)
    temporary = status_path + ".tmp"
    with open(temporary, "w") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
    os.replace(temporary, status_path)
    return previous


def remote_input(prompt="", debug=None):
    debug = debug or os.path.join(PIPELINE, "login_debug")
    images = [os.path.join(debug, name) for name in os.listdir(debug)
              if name.startswith("captcha_") and name.endswith(".png")]
    if not images:
        raise RuntimeError("EP login requested a captcha without an image")
    latest = max(images, key=lambda path: (os.stat(path).st_mtime_ns, path))
    challenge = uuid.uuid4().hex
    relative = "artifacts/captcha/" + challenge + ".png"
    target = os.path.join(JOB, relative)
    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
    shutil.copyfile(latest, target)
    os.chmod(target, 0o600)
    with open(target, "rb") as stream:
        digest = hashlib.sha256(stream.read()).hexdigest()
    files = [{"path": relative, "size": os.path.getsize(target), "sha256": digest}]
    manifest = os.path.join(JOB, "manifest.json")
    with open(manifest + ".tmp", "w") as handle:
        json.dump({"schema_version": 1, "partial": True, "files": files}, handle)
    os.replace(manifest + ".tmp", manifest)
    code_path = os.path.join(JOB, "control", "captcha-" + challenge + ".txt")
    previous = write_status(
        "awaiting_captcha", "fxt_login", challenge_id=challenge,
        message="Enter the current EP verification code within 300 seconds.",
    )
    deadline = time.monotonic() + CAPTCHA_TIMEOUT
    try:
        while not os.path.isfile(code_path):
            if time.monotonic() >= deadline:
                raise TimeoutError("EP login challenge expired after 300 seconds")
            time.sleep(0.5)
        with open(code_path) as handle:
            code = handle.read().strip()
        # The beta worker runs all stages in this process. Only legacy jobs
        # run the downloader as a separate stage.
        write_status(*previous)
        return code
    finally:
        if os.path.isfile(code_path):
            os.remove(code_path)
        os.remove(manifest)
        os.remove(target)

sys.path.insert(0, PIPELINE)
'''
    if beta:
        content += r'''
from functools import partial
from fxt_pipeline.remote import run_request

# Python 3.14's forkserver imports the worker as __mp_main__. Starting
# another pipeline there would wait for the parent's analysis lock.
def main():
    os.umask(0o077)
    print("FXT Python", sys.version, flush=True)

    request_path = os.path.join(JOB, "work", "fxt.beta.json")
    result_path = os.path.join(JOB, "work", "fxt.beta.result.json")
    secrets_path = os.path.join(JOB, "private", "secrets.json")
    with open(request_path) as stream:
        request = json.load(stream)
    credentials = None
    if os.path.isfile(secrets_path):
        with open(secrets_path) as stream:
            credentials = json.load(stream)
        os.remove(secrets_path)
    captcha = partial(remote_input, debug=os.path.join(JOB, "artifacts", "data", "login_debug"))
    kwargs = {}
    if "resume_review" not in request and os.path.isfile(os.path.join(PIPELINE, "defaults.json")):
        kwargs["save_config"] = os.path.join(JOB, "artifacts", "provenance", "config.json")
    try:
        result = run_request(request, credentials=credentials, ask_captcha=captcha, **kwargs)
    except TimeoutError as exc:
        result = {"schema_version": 1, "state": "failed",
                  "sources": {request["source"]["name"]: {"status": "failed", "failed_stage": "fxt_login", "error": str(exc)}}}
    finally:
        debug = os.path.join(JOB, "artifacts", "data", "login_debug")
        if os.path.isdir(debug):
            shutil.rmtree(debug)
    if result.get("state") == "completed":
        for name, entry in result.get("sources", {}).items():
            for filename in entry.get("products", {}).get("get_flux_lc", ()):
                if filename.endswith(".npz"):
                    import numpy as np
                    with np.load(filename) as data:
                        if not (data["fxt_time"].size or data["fxt_ul_time"].size):
                            raise RuntimeError("FXT has no measurements or upper limits for " + name)
    with open(result_path + ".tmp", "w") as stream:
        json.dump(result, stream, allow_nan=False, indent=2)
    os.replace(result_path + ".tmp", result_path)


if __name__ == "__main__":
    main()
'''
    else:
        content += r'''
builtins.input = remote_input
runpy.run_path(os.path.join(PIPELINE, "download_level1.py"), run_name="__main__")
'''
    with open(path, "w") as handle:
        handle.write(content)
    os.chmod(path, 0o700)


def redact_and_remove_secrets(config_path, secrets_path):
    config = read_json(config_path)
    config["download_level1"]["EP_USERNAME"] = "REDACTED"
    config["download_level1"]["EP_PASSWORD"] = "REDACTED"
    write_json(config_path, config, 0o600)
    if os.path.isfile(secrets_path):
        os.remove(secrets_path)


def should_pause_for_pileup(pipeline, options):
    policy = options.get("review_pileup", "if_bright")
    if policy == "never":
        return False
    if policy == "always":
        return True
    path = os.path.join(pipeline, "obs_with_bright_source.csv")
    if not os.path.isfile(path):
        return False
    with open(path, "r") as handle:
        return sum(1 for _line in handle) > 1


def copy_review_artifacts(pipeline, artifacts):
    review = os.path.join(artifacts, "review")
    if not os.path.isdir(review):
        os.makedirs(review)
    csv_path = os.path.join(pipeline, "obs_with_bright_source.csv")
    if os.path.isfile(csv_path):
        shutil.copy2(csv_path, review)
    source = os.path.join(artifacts, "data", "pileup_check")
    if os.path.isdir(source):
        target = os.path.join(review, "pileup_check")
        if os.path.isdir(target):
            shutil.rmtree(target)
        shutil.copytree(source, target)


def find_review_file(job_dir):
    control = os.path.join(job_dir, "control")
    if not os.path.isdir(control):
        return None
    for name in sorted(os.listdir(control)):
        if name.startswith("review_file"):
            return os.path.join(control, name)
    return None


def create_manifest(job_dir, request):
    files = []
    include_raw = bool(request.get("options", {}).get("include_raw"))
    for top in ("artifacts", "logs"):
        root = os.path.join(job_dir, top)
        if not os.path.isdir(root):
            continue
        for current, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ("login_debug", "captcha")]
            relative_current = os.path.relpath(current, job_dir)
            if not include_raw and relative_current.startswith(os.path.join("artifacts", "data", "l1")):
                dirs[:] = []
                continue
            for name in names:
                path = os.path.join(current, name)
                if os.path.islink(path):
                    continue
                relative = os.path.relpath(path, job_dir).replace(os.sep, "/")
                if relative == "artifacts/provenance/request.json":
                    continue
                files.append({"path": relative, "size": os.path.getsize(path), "sha256": sha256(path)})
    provenance = os.path.join(job_dir, "artifacts", "provenance")
    if not os.path.isdir(provenance):
        os.makedirs(provenance)
    sanitized = dict(request)
    options = dict(sanitized.get("options", {}))
    overrides = options.get("config_overrides")
    if isinstance(overrides, dict) and isinstance(overrides.get("download"), dict):
        options["config_overrides"] = dict(overrides, download={
            key: value for key, value in overrides["download"].items()
            if key not in ("ep_username", "ep_password")
        })
        sanitized["options"] = options
    write_json(os.path.join(provenance, "request.json"), sanitized, 0o600)
    path = os.path.join(provenance, "request.json")
    files.append({"path": os.path.relpath(path, job_dir).replace(os.sep, "/"), "size": os.path.getsize(path), "sha256": sha256(path)})
    manifest = {
        "schema_version": 1, "job_id": request["job_id"], "pipeline": request["pipeline"],
        "created_at": utc_now_iso(), "files": sorted(files, key=lambda item: item["path"]),
    }
    write_json(os.path.join(job_dir, "manifest.json"), manifest, 0o600)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def ensure_parent(path):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)


def shell_quote(value):
    try:
        from shlex import quote
        return quote(str(value))
    except ImportError:
        import pipes
        return pipes.quote(str(value))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["run", "resume"])
    parser.add_argument("--job-dir", required=True)
    args = parser.parse_args()
    job_dir = os.path.realpath(args.job_dir)
    with open(within(job_dir, ".runner.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("This job already has an active runner")
        run_job(job_dir, args.mode == "resume")


def run_job(job_dir, resume):
    request = read_json(os.path.join(job_dir, "request.json"))
    if request.get("schema_version") != 1:
        raise ValueError("Unsupported request schema")
    update_status(job_dir, "staging", "prepare")
    try:
        if request["pipeline"] == "wxt":
            finished = run_wxt(job_dir, request, resume)
        elif request["pipeline"] == "fxt":
            finished = run_fxt(job_dir, request, resume)
        else:
            raise ValueError("Unsupported pipeline")
        if finished:
            create_manifest(job_dir, request)
            update_status(job_dir, "completed", "complete")
    except Exception as exc:
        private = os.path.join(job_dir, "private", "secrets.json")
        config = os.path.join(job_dir, "work", "fxt.config.json")
        if os.path.isfile(config):
            try:
                redact_and_remove_secrets(config, private)
            except Exception:
                pass
        elif os.path.isfile(private):
            os.remove(private)
        try:
            create_manifest(job_dir, request)
        except Exception:
            pass
        update_status(job_dir, "failed", "runner", str(exc), error_type=type(exc).__name__)
        raise


if __name__ == "__main__":
    main()
