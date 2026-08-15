import importlib.util
import json
from pathlib import Path


RUNNER = Path(__file__).parents[1] / "src" / "eptools" / "_server_runner.py"


def load_runner():
    spec = importlib.util.spec_from_file_location("eptools_server_runner", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_status_write_is_atomic_and_preserves_job_id(tmp_path):
    runner = load_runner()
    (tmp_path / "request.json").write_text(
        json.dumps({"job_id": "job-1", "pipeline": "wxt"}), encoding="utf-8"
    )
    runner.update_status(str(tmp_path), "running", "test")
    assert json.loads((tmp_path / "status.json").read_text())["state"] == "running"
    assert not list(tmp_path.glob("status.json.tmp.*"))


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
    path.write_text("name,obs_id\nEP260809a,06800001696\n", encoding="utf-8")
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
            {"obs_id": "01709277768", "cmos_id": "37", "role": "post_pointed"},
            {"obs_id": "06800001692", "cmos_id": "32", "role": "pre_pointed"},
            {"obs_id": "01709277768", "cmos_id": "14", "role": "post_pointed"},
        ],
    }
    ordered = runner.ordered_wxt_observations(source)
    assert [(item["obs_id"], item["cmos_id"]) for item in ordered] == [
        ("06800001692", "32"),
        ("01709277768", "14"),
        ("01709277768", "37"),
    ]


def test_bundled_wxt_init_does_not_depend_on_a_login_alias():
    script = (RUNNER.parent / "_wxt_init.sh").read_text(encoding="utf-8")
    assert "HEADAS=/mnt/soft/epwxtdas/" in script
    assert "CALDB=/mnt/wxt_fm_caldb/caldb" in script
    assert "epwxtinit" not in script
