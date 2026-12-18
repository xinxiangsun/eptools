"""Configuration reads must not deploy code or substitute another version's defaults."""

import json
from contextlib import nullcontext
import subprocess
import tarfile

import pytest

from eptools import EPPipelineClient
from eptools.__main__ import main
from eptools.client import _revision


JOB = "00000000-0000-0000-0000-000000000007"


class ReadOnly:
    def __init__(self):
        self.files = {}

    def username(self):
        return "observer"

    def exists(self, path):
        return path in self.files

    def get_bytes(self, path):
        return self.files[path].encode()

    def get_json(self, path):
        return json.loads(self.files[path])


@pytest.fixture
def remote(monkeypatch):
    transport = ReadOnly()
    monkeypatch.setattr(EPPipelineClient, "_transport", lambda self, host: nullcontext(transport))
    return transport.files


def test_current_and_job_are_independent_even_with_auto_deploy(remote):
    client = EPPipelineClient(auto_deploy=True)
    base = client.remote_install_roots["wxt"] + "/pipelines/wxt"
    job = client.remote_job_roots["wxt"] + "/observer/" + JOB
    remote[base + "/CURRENT"] = "old\n"
    remote[base + "/old/config.json"] = '{"execution":{"num_procs":24}}'
    remote[base + "/new/defaults.json"] = '{"execution":{"num_procs":8}}'
    remote[job + "/request.json"] = json.dumps({"job_id": JOB, "pipeline": "wxt"})
    remote[job + "/artifacts/provenance/config.json"] = '{"execution":{"num_procs":1}}'
    assert client.config("wxt", "execution.num_procs") == 24
    remote[base + "/CURRENT"] = "new"
    assert client.config("wxt", "execution") == {"num_procs": 8}
    del remote[base + "/CURRENT"]
    assert client.config("wxt", "execution.num_procs", job_id=JOB) == 1
    assert client.attach(JOB, "wxt").config("execution") == {"num_procs": 1}
    with pytest.raises(KeyError, match="execution.unknown"):
        client.config("wxt", "execution.unknown", job_id=JOB)


def test_legacy_fxt_names_and_credentials(remote, capsys):
    client = EPPipelineClient()
    job = client.remote_job_roots["fxt"] + "/observer/" + JOB
    remote[job + "/request.json"] = json.dumps({"job_id": JOB, "pipeline": "fxt"})
    remote[job + "/work/fxt.config.json"] = json.dumps({
        "download_level1": {"EP_USERNAME": "test-user", "EP_PASSWORD": "test-password"},
        "fit_all": {"DEFAULT_Z": 0.5, "USE_REAL_Z_TO_FIT": False},
    })
    values = client.config("fxt", job_id=JOB)
    assert "test-user" not in str(values) and "test-password" not in str(values)
    assert client.config("fxt", "download_level1.EP_PASSWORD", job_id=JOB) == "<redacted>"
    main(["config", "fxt", "--job", JOB, "fit_all.default_z"])
    assert capsys.readouterr().out.strip() == "0.5"
    main(["config", "fxt", "fit_all.USE_REAL_Z_TO_FIT", "--job-id", JOB])
    assert capsys.readouterr().out.strip() == "false"
    main(["config", "fxt", "--job", JOB, "fit_all", "--names"])
    assert capsys.readouterr().out.splitlines() == ["fit_all.default_z", "fit_all.use_real_z_to_fit"]


def test_missing_job_snapshot_never_uses_current_or_request_overrides(remote):
    client = EPPipelineClient()
    job = client.remote_job_roots["wxt"] + "/observer/" + JOB
    with pytest.raises(FileNotFoundError, match="does not exist"):
        client.config("wxt", job_id=JOB)
    remote[job + "/request.json"] = json.dumps({"job_id": JOB, "pipeline": "wxt"})
    remote[job + "/work/wxt.beta.json"] = '{"config":{"timing":{"bin_width":2}}}'
    with pytest.raises(FileNotFoundError, match="No saved configuration"):
        client.config("wxt", job_id=JOB)
    remote[job + "/request.json"] = json.dumps({"job_id": JOB, "pipeline": "fxt"})
    with pytest.raises(ValueError, match="does not match"):
        client.config("wxt", job_id=JOB)


def test_remote_cli_is_independent_of_local_packages(remote, capsys):
    base = EPPipelineClient().remote_install_roots["wxt"] + "/pipelines/wxt"
    remote[base + "/CURRENT"] = "version"
    remote[base + "/version/defaults.json"] = '{"timing":{"bin_width":0.5}}'
    main(["config", "wxt", "--remote", "--json"])
    assert json.loads(capsys.readouterr().out) == {"timing": {"bin_width": 0.5}}
    main(["config", "wxt", "--remote", "timing.bin_width"])
    assert capsys.readouterr().out.strip() == "0.5"
    with pytest.raises(SystemExit):
        main(["config", "wxt", "--remote", "timing.bad"])
    assert "timing.bad" in capsys.readouterr().err
    remote[base + "/CURRENT"] = "../outside"
    with pytest.raises(ValueError, match="CURRENT"):
        EPPipelineClient().config("wxt")
    with pytest.raises(ValueError, match="UUID"):
        EPPipelineClient().config("wxt", job_id="../outside")


def test_deploy_exports_defaults_from_the_selected_checkout(tmp_path):
    package = tmp_path / "wxt_pipeline"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "remote.py").touch()
    (package / "__main__.py").write_text(
        "import sys\nassert sys.argv[1:] == ['config', '--json']\n"
        "print('{\"timing\": {\"bin_width\": 1.5}}')\n"
    )
    (tmp_path / "defaults.json").write_text('{"stale":true}')

    class Upload:
        def put_file(self, local_path, remote_path, mode):
            with tarfile.open(local_path) as archive:
                assert archive.getnames().count("defaults.json") == 1
                assert json.load(archive.extractfile("defaults.json")) == {"timing": {"bin_width": 1.5}}

        def run(self, command):
            assert "CURRENT" in command

    EPPipelineClient()._upload_pipeline(Upload(), tmp_path, "/shared/pipelines/wxt/v1", "v1")


def test_local_config_changes_produce_distinct_deployment_revisions(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    git("init", "-q")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-qm", "initial")
    clean = _revision(tmp_path)
    path = tmp_path / "config.py"
    path.write_text("threshold = 3")
    untracked = _revision(tmp_path)
    path.write_text("threshold = 4")
    git("add", "config.py")
    staged = _revision(tmp_path)
    path.write_text("threshold = 5")
    assert len({clean, untracked, staged, _revision(tmp_path)}) == 4
