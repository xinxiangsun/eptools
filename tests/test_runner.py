import importlib.util
import json
import re
import sys
import warnings
from pathlib import Path

import pytest


RUNNER = Path(__file__).parents[1] / "src" / "eptools" / "_server_runner.py"


def load_runner():
    spec = importlib.util.spec_from_file_location("eptools_server_runner", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("version, shell_mode", [("v2.0", "-c"), ("v1.30", "-lc")])
def test_fxt_container_uses_the_matching_caldb(version, shell_mode):
    runner = load_runner()
    image = f"ep-fxt-pipeline:{version}"
    command = runner.docker_command("/jobs/example", image, "fxtchain -V")
    assert f"type=bind,src=/NFS/CALDB/FXT_CALDB_{version},dst=/caldb,readonly" in command
    assert "HOME=/job/work/home" in command
    assert "HEADASNOQUERY=1" in command
    assert "HEADASPROMPT=/dev/null" in command
    assert "/jobs/example/work/pipeline:/job/work/home/eptatools" in command
    assert command[command.index("-w") + 1] == "/job/work/home/eptatools"
    assert command[-4:] == [image, "bash", shell_mode, "fxtchain -V"]


def test_status_write_is_atomic_and_preserves_job_id(tmp_path):
    runner = load_runner()
    (tmp_path / "request.json").write_text(
        json.dumps({"job_id": "job-1", "pipeline": "wxt"}), encoding="utf-8"
    )
    runner.update_status(str(tmp_path), "running", "test")
    assert json.loads((tmp_path / "status.json").read_text())["state"] == "running"
    assert not list(tmp_path.glob("status.json.tmp.*"))


def test_wxt_config_works_with_efxt_analysis_path_concatenation(tmp_path, monkeypatch):
    runner = load_runner()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "config.json").write_text(json.dumps({"paths": {}, "execution": {}, "region": {}}))
    init_script = tmp_path / "wxt-init.sh"
    init_script.touch()
    job = tmp_path / "job"
    job.mkdir()
    request = {
        "job_id": "job-1", "pipeline": "wxt",
        "source": {
            "name": "example-source", "ra": 123.45, "dec": -12.3, "t0": "2000-01-01T00:00:00.000",
            "observations": [{"obs_id": "00000000001", "cmos_id": "32"}],
        },
        "deployment": {"pipeline_root": str(snapshot), "wxt_init_script": str(init_script)},
    }
    (job / "request.json").write_text(json.dumps(request))

    def check_paths(*args):
        config = json.loads((job / "work" / "wxt.config.json").read_text())
        relative = "example-source/00000000001_32/ep00000000001wxt32po_cl.evt"
        assert config["paths"]["results_dir"] + relative == str(job / "artifacts" / "results" / relative)

    monkeypatch.setattr(runner, "run_logged", check_paths)
    assert runner.run_wxt(str(job), request, resume=False)


def test_safe_component_rejects_path_escapes():
    runner = load_runner()
    for bad in ("", ".", "..", "a/b", "..\\x", "n\x00me", "/abs"):
        with pytest.raises(ValueError):
            runner.safe_component(bad, "test")
    assert runner.safe_component("example-source", "test") == "example-source"


def test_within_blocks_symlink_escape(tmp_path):
    runner = load_runner()
    outside = tmp_path / "outside"
    outside.mkdir()
    base = tmp_path / "base"
    (base / "results").mkdir(parents=True)
    (base / "results" / "link").symlink_to(outside)
    assert runner.within(str(base), "results", "ok.reg") == str(base / "results" / "ok.reg")
    with pytest.raises(ValueError):
        runner.within(str(base), "results", "link", "escape.reg")


def test_run_wxt_rejects_unsafe_source_name_before_writing(tmp_path):
    runner = load_runner()
    request = {"source": {"name": "../evil"}, "deployment": {"pipeline_root": "/tmp/unused"}}
    with pytest.raises(ValueError):
        runner.run_wxt(str(tmp_path), request, False)
    assert not list(tmp_path.iterdir())


def test_utc_now_iso_matches_legacy_format_without_deprecation():
    runner = load_runner()
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        stamp = runner.utc_now_iso()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z", stamp)


def test_manifest_excludes_level1_by_default(tmp_path):
    runner = load_runner()
    product = tmp_path / "artifacts" / "data" / "final_results" / "result.csv"
    raw = tmp_path / "artifacts" / "data" / "l1" / "raw.zip"
    product.parent.mkdir(parents=True)
    raw.parent.mkdir(parents=True)
    product.write_text("ok", encoding="utf-8")
    raw.write_text("raw", encoding="utf-8")
    request = {"schema_version": 1, "job_id": "job-1", "pipeline": "fxt", "options": {}}
    runner.create_manifest(str(tmp_path), request)
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    paths = {item["path"] for item in manifest["files"]}
    assert "artifacts/data/final_results/result.csv" in paths
    assert "artifacts/data/l1/raw.zip" not in paths


def test_fxt_fails_when_round1_exits_without_products(tmp_path, monkeypatch):
    runner = load_runner()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "config.json").write_text(json.dumps({"common": {}, "download_level1": {}}))
    job = tmp_path / "job"
    (job / "private").mkdir(parents=True)
    (job / "private" / "secrets.json").write_text(json.dumps({"ep_username": "", "ep_password": ""}))
    request = {
        "schema_version": 1, "job_id": "job-1", "pipeline": "fxt",
        "source": {"name": "example-source", "ra": 123.45, "dec": -12.3, "t0": "2000-01-01T00:00:00"},
        "deployment": {"pipeline_root": str(snapshot)},
    }
    (job / "request.json").write_text(json.dumps(request))
    stages = []

    def log_without_products(command, cwd, log_path):
        log = Path(log_path)
        log.parent.mkdir(exist_ok=True)
        log.write_text("stage exited without products\n")
        stages.append(log.name)

    monkeypatch.setattr(runner, "run_logged", log_without_products)
    monkeypatch.setattr(sys, "argv", [str(RUNNER), "run", "--job-dir", str(job)])
    with pytest.raises(RuntimeError, match="FXT run_round1 produced no observation"):
        runner.main()
    assert stages == ["fxt-download.log", "fxt-run_round1.log"]
    status = json.loads((job / "status.json").read_text())
    assert status["state"] == "failed"
    assert "logs/fxt-run_round1.log" in status["message"]
    manifest = json.loads((job / "manifest.json").read_text())
    assert "logs/fxt-run_round1.log" in {item["path"] for item in manifest["files"]}


def test_pileup_policy_detects_nonempty_csv(tmp_path):
    runner = load_runner()
    path = tmp_path / "obs_with_bright_source.csv"
    path.write_text("name,obs_id\nexample-source,00000000003\n", encoding="utf-8")
    assert runner.should_pause_for_pileup(str(tmp_path), {"review_pileup": "if_bright"})


def test_pileup_policy_ignores_header_only_csv(tmp_path):
    runner = load_runner()
    path = tmp_path / "obs_with_bright_source.csv"
    path.write_text("name,obs_id\n", encoding="utf-8")
    assert not runner.should_pause_for_pileup(
        str(tmp_path), {"review_pileup": "if_bright"}
    )


def test_wxt_auto_observations_are_ordered_for_legacy_pipeline():
    runner = load_runner()
    source = {
        "auto_obs": True,
        "observations": [
            {"obs_id": "00000000002", "cmos_id": "37", "role": "post_pointed"},
            {"obs_id": "00000000001", "cmos_id": "32", "role": "pre_pointed"},
            {"obs_id": "00000000002", "cmos_id": "14", "role": "post_pointed"},
        ],
    }
    ordered = runner.ordered_wxt_observations(source)
    assert [(item["obs_id"], item["cmos_id"]) for item in ordered] == [
        ("00000000001", "32"),
        ("00000000002", "14"),
        ("00000000002", "37"),
    ]


def test_bundled_wxt_init_does_not_depend_on_a_login_alias():
    script = (RUNNER.parent / "_wxt_init.sh").read_text(encoding="utf-8")
    assert "HEADAS=/mnt/soft/epwxtdas/" in script
    assert "CALDB=/mnt/wxt_fm_caldb/caldb" in script
    assert "epwxtinit" not in script


def beta_job(tmp_path, instrument, options):
    snapshot = tmp_path / "snapshot"
    (snapshot / (instrument + "_pipeline")).mkdir(parents=True)
    (snapshot / (instrument + "_pipeline") / "remote.py").touch()
    init = tmp_path / "wxt-init.sh"
    init.touch()
    job = tmp_path / "job"
    job.mkdir()
    request = {
        "schema_version": 1,
        "job_id": "job-1",
        "pipeline": instrument,
        "source": {
            "name": "example", "ra": 10.0, "dec": -2.0, "t0": "2026-01-01T00:00:00",
            "nh_galactic": 0.1,
        },
        "deployment": {"pipeline_root": str(snapshot), "wxt_init_script": str(init)},
        "options": options,
    }
    (job / "request.json").write_text(json.dumps(request))
    return job, request


def test_wxt_beta_uses_job_paths_config_and_analysis_only_review_resume(tmp_path, monkeypatch):
    runner = load_runner()
    job, request = beta_job(tmp_path, "wxt", {
        "review_regions": True,
        "config_overrides": {"timing": {"rebin": {"sn_threshold": 4.0}}},
    })
    request["deployment"]["wxt_python"] = "/opt/wxt env/bin/python"
    (tmp_path / "snapshot/defaults.json").write_text("{}")
    request["source"].update(auto_obs=True, observations=[
        {"obs_id": "00000000002", "cmos_id": "13", "role": "post_pointed"},
        {"obs_id": "00000000001", "cmos_id": "32", "role": "pre_pointed"},
    ])
    calls = []

    def run(command, *args):
        assert "'/opt/wxt env/bin/python'" in command[-1]
        assert ":/opt/wxt env/bin':$PATH" in command[-1]
        assert "pyregion" in command[-1]
        scratch = Path(args[-1]["TMPDIR"])
        assert scratch.parent == job.parent and scratch.name.startswith(".wxt-")
        assert scratch.is_dir() and not scratch.stat().st_mode & 0o077
        assert "-m wxt_pipeline.remote" in command[-1]
        assert "--save-config " + str(job / "artifacts/provenance/config.json") in command[-1]
        payload = json.loads((job / "work/wxt.beta.json").read_text())
        calls.append(payload)
        state, status = ("needs_review", "needs_review") if len(calls) == 1 else ("completed", "success")
        products = {}
        for key in ("summary", "lightcurve"):
            target = job / "artifacts" / key
            target.write_text("fixture")
            products[key] = str(target)
        (job / "work/wxt.beta.result.json").write_text(json.dumps({
            "schema_version": 1, "state": state, "sources": {"example": {"status": status, "products": products}},
        }))

    monkeypatch.setattr(runner, "run_logged", run)
    assert not runner.run_wxt(str(job), request, False)
    assert not list(job.parent.glob(".wxt-*"))
    assert (job / "manifest.json").is_file()
    assert calls[0]["stage"] == "all"
    assert calls[0]["source"]["observations"] == [["00000000001", "32"], ["00000000002", "13"]]
    assert calls[0]["config"]["timing"]["rebin"]["sn_threshold"] == 4.0
    assert calls[0]["config"]["region"] == {"to_check_images": True, "save_current_back": True}
    (job / "control").mkdir()
    (job / "control/review_file.reg").write_text("fk5")
    assert runner.run_wxt(str(job), request, True)
    assert calls[1]["stage"] == "analyze" and not calls[1]["config"]["region"]["to_check_images"]
    assert (job / "artifacts/results/user_back_regions/example_back_user.reg").read_text() == "fk5"


def test_fxt_beta_keeps_credentials_local_and_only_resumes_saved_review(tmp_path, monkeypatch):
    runner = load_runner()
    job, request = beta_job(tmp_path, "fxt", {
        "config_overrides": {"fit_all": {"default_z": 0.5}}, "review_pileup": "always",
    })
    secrets = job / "private/secrets.json"
    secrets.parent.mkdir()
    secrets.write_text('{"ep_username":"test","ep_password":"test"}')
    review = job / "artifacts/data/pileup_review/review.json"
    review.parent.mkdir(parents=True)
    review.touch()
    calls = []

    def run(command, *args):
        assert command[-1] == "python /job/work/fxt_beta_wrapper.py"
        payload = json.loads((job / "work/fxt.beta.json").read_text())
        calls.append(payload)
        wrapper = job / "work/fxt_beta_wrapper.py"
        compile(wrapper.read_text(), str(wrapper), "exec")
        assert not any("ep_password" in str(value) for value in payload.values())
        state, status = ("needs_review", "needs_review") if len(calls) == 1 else ("completed", "success")
        products = {}
        for key, name in (("get_ctrt_lc", "counts.npz"), ("fit_all", "fit.csv"), ("get_flux_lc", "flux.npz")):
            (job / "artifacts" / name).write_text("fixture")
            products[key] = ["/job/artifacts/" + name]
        (job / "work/fxt.beta.result.json").write_text(json.dumps({
            "schema_version": 1, "state": state, "sources": {"example": {"status": status, "products": products}},
            "review": {"path": "/job/artifacts/data/pileup_review/review.json"},
        }))

    monkeypatch.setattr(runner, "run_logged", run)
    assert not runner.run_fxt(str(job), request, False)
    assert not secrets.exists()
    assert calls[0]["config"] == {
        "fit_all": {"default_z": 0.5}, "common": {"data_root": "/job/artifacts/data"},
    }
    assert runner.run_fxt(str(job), request, True)
    assert calls[1] == {
        "schema_version": 1, "resume_review": "/job/artifacts/data/pileup_review/review.json",
    }


def test_fxt_worker_preserves_initial_settings_on_resume(tmp_path, monkeypatch):
    from types import ModuleType

    runner = load_runner()
    job = tmp_path / "job"
    work = job / "work"
    work.mkdir(parents=True)
    (work / "defaults.json").write_text("{}")
    wrapper = work / "worker.py"
    runner.write_download_wrapper(str(wrapper), beta=True)
    code = wrapper.read_text().replace('JOB = "/job"', f"JOB = {str(job)!r}")
    monkeypatch.chdir(work)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    module = ModuleType("fxt_pipeline.remote")
    snapshots = []

    def run_request(payload, **kwargs):
        snapshots.append(kwargs.get("save_config"))
        return {"state": "completed"}

    module.run_request = run_request
    monkeypatch.setitem(sys.modules, "fxt_pipeline.remote", module)
    exec(compile(code, str(wrapper), "exec"), {"__name__": "__mp_main__"})
    assert snapshots == []
    for request in ({"source": {}}, {"resume_review": "review.json"}):
        (work / "fxt.beta.json").write_text(json.dumps(request))
        exec(compile(code, str(wrapper), "exec"), {"__name__": "__main__"})
    assert snapshots == [str(job / "artifacts/provenance/config.json"), None]


def test_legacy_snapshot_rejects_configuration_overrides(tmp_path):
    runner = load_runner()
    job, request = beta_job(tmp_path, "fxt", {"config_overrides": {"fit_all": {"default_z": 0.5}}})
    Path(request["deployment"]["pipeline_root"], "fxt_pipeline", "remote.py").unlink()
    with pytest.raises(ValueError, match="EFXT beta snapshot"):
        runner.run_fxt(str(job), request, False)


@pytest.mark.parametrize("expired", [False, True])
def test_fxt_callback_only_exposes_the_current_png(tmp_path, monkeypatch, expired):
    from types import ModuleType

    runner = load_runner()
    job = tmp_path / "job"
    for directory in ("work", "control", "artifacts/data/login_debug"):
        (job / directory).mkdir(parents=True)
    (job / "status.json").write_text('{"state":"running","stage":"fxt_pipeline"}')
    (job / "work/fxt.beta.json").write_text('{"source":{"name":"example"}}')
    wrapper = job / "work/worker.py"
    runner.write_download_wrapper(str(wrapper), beta=True)
    code = wrapper.read_text().replace('JOB = "/job"', f"JOB = {str(job)!r}")
    if expired:
        code = code.replace("CAPTCHA_TIMEOUT = 300", "CAPTCHA_TIMEOUT = 0")
    debug = job / "artifacts/data/login_debug"
    (debug / "captcha_old.png").write_bytes(b"previous")
    (debug / "login.html").write_text("private fixture")
    (debug / "captcha_today.png").write_bytes(b"current")
    monkeypatch.chdir(job / "work")
    monkeypatch.setattr(sys, "path", sys.path.copy())
    module = ModuleType("fxt_pipeline.remote")

    def run_request(payload, *, ask_captcha, **kwargs):
        import time

        def reply(_):
            status = json.loads((job / "status.json").read_text())
            assert status["state"] == "awaiting_captcha"
            challenge = status["challenge_id"]
            files = json.loads((job / "manifest.json").read_text())["files"]
            assert [f["path"] for f in files] == ["artifacts/captcha/" + challenge + ".png"]
            assert (job / files[0]["path"]).read_bytes() == b"current"
            (job / "control" / ("captcha-" + challenge + ".txt")).write_text("1234")

        monkeypatch.setattr(time, "sleep", reply)
        assert ask_captcha("Enter code") == "1234"
        status = json.loads((job / "status.json").read_text())
        assert (status["state"], status["stage"]) == ("running", "fxt_pipeline")
        assert "challenge_id" not in status
        return {"state": "completed"}

    module.run_request = run_request
    monkeypatch.setitem(sys.modules, "fxt_pipeline.remote", module)
    exec(compile(code, str(wrapper), "exec"), {"__name__": "__main__"})
    out = json.loads((job / "work/fxt.beta.result.json").read_text())
    assert out["state"] == ("failed" if expired else "completed")
    assert not (job / "manifest.json").exists()
    assert not list((job / "control").iterdir())
    assert not list((job / "artifacts/captcha").iterdir())
    assert not debug.exists()


@pytest.mark.parametrize("instrument", ["wxt", "fxt"])
def test_empty_beta_products_cannot_report_success(tmp_path, instrument):
    runner = load_runner()
    job, request = beta_job(tmp_path, instrument, {})
    result = job / "result.json"
    result.write_text(json.dumps({"schema_version": 1, "state": "completed",
                                  "sources": {"example": {"status": "success", "products": {}}}}))
    with pytest.raises(RuntimeError, match="missing required products"):
        runner.beta_result(str(job), request, str(result), str(job / "artifacts"), "example", "review")
