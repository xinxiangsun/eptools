import importlib.util
import json
import re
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
