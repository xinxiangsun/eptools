#!/usr/bin/env python3
"""Python-3.6-compatible remote runner deployed as a standalone file."""

from __future__ import print_function

import argparse
import csv
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time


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


def run_wxt(job_dir, request, resume):
    source = request["source"]
    name = safe_component(source.get("name"), "source.name")
    work = os.path.join(job_dir, "work")
    pipeline = os.path.join(work, "pipeline")
    artifacts = os.path.join(job_dir, "artifacts")
    copy_pipeline(request["deployment"]["pipeline_root"], pipeline)
    if not os.path.isdir(artifacts):
        os.makedirs(artifacts)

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
            destination = within(artifacts, "results", name + "_back_user.reg")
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
        update_status(job_dir, "needs_review", "wxt_regions", "Upload the selected DS9 background region and resume.")
        return False
    return True


def ordered_wxt_observations(source):
    observations = list(source["observations"])
    if not source.get("auto_obs"):
        return observations
    pre = [item for item in observations if item.get("role") in ("pre_pointed", "pre_slew")]
    post = [item for item in observations if item.get("role") in ("post_pointed", "post_slew")]
    by_cmos = dict((item["cmos_id"], item) for item in post)
    if not pre or set(by_cmos) != {"14", "37"} or len(post) != 2:
        raise ValueError(
            "Legacy WXT auto_obs requires pre-pointed entries plus "
            "post-pointed CMOS14 and CMOS37"
        )
    if len(set(item["obs_id"] for item in pre)) != 1:
        raise ValueError("All pre-pointed entries must share one obs_id")
    if len(set(item["obs_id"] for item in post)) != 1:
        raise ValueError("Both post-pointed entries must share one obs_id")
    return pre + [by_cmos["14"], by_cmos["37"]]


def docker_command(job_dir, image, command):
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
        "-e", "FXT_CONFIG=/job/work/fxt.config.json",
        "-v", job_dir + ":/job", "-v", "/NFS/fxtdata:/root/fxtdata",
        "-v", pipeline_mount,
        "--mount", "type=bind,src=/NFS/CALDB/FXT_CALDB_%s,dst=/caldb,readonly" % caldb_version,
        "-w", container_workdir, image, "bash", shell_mode, command,
    ]


def run_fxt(job_dir, request, resume):
    source = request["source"]
    name = safe_component(source.get("name"), "source.name")
    options = request.get("options", {})
    image = options.get("fxt_image", "ep-fxt-pipeline:v2.0")
    work = os.path.join(job_dir, "work")
    pipeline = os.path.join(work, "pipeline")
    artifacts = os.path.join(job_dir, "artifacts")
    copy_pipeline(request["deployment"]["pipeline_root"], pipeline)
    for path in (artifacts, os.path.join(work, "home"), os.path.join(work, "matplotlib")):
        if not os.path.isdir(path):
            os.makedirs(path)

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
        if script == "check_pileup.py" and should_pause_for_pileup(pipeline, options):
            copy_review_artifacts(pipeline, artifacts)
            update_status(job_dir, "needs_review", "fxt_pileup", "Review obs_with_bright_source.csv and resume.")
            return False
    return True


def write_download_wrapper(path):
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

def write_status(state, stage, message=None):
    status_path = os.path.join(JOB, "status.json")
    with open(status_path) as handle:
        value = json.load(handle)
    value.update({"state": state, "stage": stage, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    if message:
        value["message"] = message
    temporary = status_path + ".tmp"
    with open(temporary, "w") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
    os.replace(temporary, status_path)

def remote_input(prompt=""):
    debug = os.path.join(PIPELINE, "login_debug")
    captcha_dir = os.path.join(JOB, "artifacts", "captcha")
    os.makedirs(captcha_dir, exist_ok=True)
    if os.path.isdir(debug):
        for name in os.listdir(debug):
            if name.lower().endswith((".png", ".html")):
                source = os.path.join(debug, name)
                target = os.path.join(captcha_dir, name)
                if os.path.isfile(source):
                    import shutil
                    shutil.copy2(source, target)
    files = []
    for current, _dirs, names in os.walk(os.path.join(JOB, "artifacts")):
        for name in names:
            path = os.path.join(current, name)
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            files.append({
                "path": os.path.relpath(path, JOB).replace(os.sep, "/"),
                "size": os.path.getsize(path),
                "sha256": digest.hexdigest(),
            })
    manifest_path = os.path.join(JOB, "manifest.json")
    with open(manifest_path + ".tmp", "w") as handle:
        json.dump({"schema_version": 1, "partial": True, "files": files}, handle, indent=2, sort_keys=True)
    os.replace(manifest_path + ".tmp", manifest_path)
    write_status("awaiting_captcha", "fxt_login", "Download the captcha image and call provide_captcha(code).")
    code_path = os.path.join(JOB, "control", "captcha.txt")
    while not os.path.isfile(code_path):
        time.sleep(1)
    with open(code_path) as handle:
        code = handle.read().strip()
    os.remove(code_path)
    write_status("downloading", "fxt_download")
    return code

builtins.input = remote_input
sys.path.insert(0, PIPELINE)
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
            relative_current = os.path.relpath(current, job_dir)
            if not include_raw and relative_current.startswith(os.path.join("artifacts", "data", "l1")):
                dirs[:] = []
                continue
            for name in names:
                path = os.path.join(current, name)
                relative = os.path.relpath(path, job_dir).replace(os.sep, "/")
                files.append({"path": relative, "size": os.path.getsize(path), "sha256": sha256(path)})
    provenance = os.path.join(job_dir, "artifacts", "provenance")
    if not os.path.isdir(provenance):
        os.makedirs(provenance)
    sanitized = dict(request)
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
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["run", "resume"])
    parser.add_argument("--job-dir", required=True)
    args = parser.parse_args()
    job_dir = os.path.realpath(args.job_dir)
    request = read_json(os.path.join(job_dir, "request.json"))
    if request.get("schema_version") != 1:
        raise ValueError("Unsupported request schema")
    update_status(job_dir, "staging", "prepare")
    try:
        if request["pipeline"] == "wxt":
            finished = run_wxt(job_dir, request, args.mode == "resume")
        elif request["pipeline"] == "fxt":
            finished = run_fxt(job_dir, request, args.mode == "resume")
        else:
            raise ValueError("Unsupported pipeline")
        if finished:
            create_manifest(job_dir, request)
            update_status(job_dir, "completed", "complete")
        else:
            create_manifest(job_dir, request)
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
