from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from eptools import EPPipelineClient, HostProfile


class UsernameTransport:
    def username(self):
        return "observer1"


class UploadTransport:
    def __init__(self):
        self.command = None

    def put_file(self, local_path, remote_path, mode=None):
        assert local_path.is_file()
        assert mode == 0o644

    def run(self, command):
        self.command = command


def test_default_remote_layout_is_shared_and_absolute():
    client = EPPipelineClient()
    assert client.remote_install_roots == {
        "wxt": "/mnt/eptools/software",
        "fxt": "/NFS/ep-pipeline/software/eptools",
    }
    assert client.remote_job_roots == {
        "wxt": "/mnt/eptools/jobs",
        "fxt": "/NFS/ep-pipeline/jobs",
    }
    assert client._user_job_root(UsernameTransport(), "wxt") == (
        "/mnt/eptools/jobs/observer1"
    )


def test_relative_remote_root_is_rejected():
    with pytest.raises(ValueError, match="absolute POSIX path"):
        EPPipelineClient(
            remote_install_roots={"wxt": ".eptools", "fxt": "/NFS/shared/eptools"}
        )


def test_personal_home_remote_root_is_rejected():
    with pytest.raises(ValueError, match="shared non-home"):
        EPPipelineClient(
            remote_job_roots={"wxt": "/home/me/jobs", "fxt": "/NFS/shared/jobs"}
        )


def test_legacy_remote_base_fails_loudly():
    with pytest.raises(ValueError, match="no longer supported"):
        EPPipelineClient(remote_base=".eptools")


def test_automatic_deployment_is_opt_in():
    assert EPPipelineClient().auto_deploy is False


def test_ssh_credentials_can_differ_per_host():
    client = EPPipelineClient(hosts={
        "wxt": HostProfile("epserver", username="observer-wxt", password="wxt-test-secret"),
        "fxt": HostProfile("server", username="observer-fxt", password="fxt-test-secret"),
    })
    for alias, instrument in [("epserver", "wxt"), ("server", "fxt")]:
        transport = client._transport(alias)
        assert transport.profile.username == f"observer-{instrument}"
        assert transport.password == f"{instrument}-test-secret"
        assert transport.password not in repr(transport.profile)


def test_shared_ssh_credentials_are_still_supported():
    client = EPPipelineClient(ssh_username="observer", ssh_password="shared-test-secret")
    for alias in ("epserver", "server"):
        transport = client._transport(alias)
        assert transport.profile.username == "observer"
        assert transport.password == "shared-test-secret"


def test_regular_submissions_follow_current_even_with_a_local_checkout(tmp_path):
    client = EPPipelineClient(local_pipeline_roots={"fxt": str(tmp_path)})
    runner = Path(__file__).parents[1] / "src/eptools/_server_runner.py"
    transport = UsernameTransport()
    transport.profile = SimpleNamespace(alias="server")
    transport.exists = lambda path: True
    files = {
        "/NFS/ep-pipeline/software/eptools/bin/runner.py.sha256": sha256(runner.read_bytes()).hexdigest().encode(),
        "/NFS/ep-pipeline/software/eptools/pipelines/fxt/CURRENT": b"revision1\n",
    }
    transport.get_bytes = files.__getitem__

    assert client._ensure_remote_context(transport, "fxt", force=False)["revision"] == "revision1"
    files["/NFS/ep-pipeline/software/eptools/pipelines/fxt/CURRENT"] = b"revision2\n"
    assert client._ensure_remote_context(transport, "fxt", force=False)["revision"] == "revision2"


def test_deployment_requires_an_explicit_local_checkout():
    client = EPPipelineClient()
    assert client.local_pipeline_roots == {}
    with pytest.raises(ValueError, match="local_pipeline_roots"):
        client._ensure_remote_context(None, "wxt", force=True)


def test_pipeline_snapshot_removes_group_and_other_write_bits(tmp_path):
    (tmp_path / "run_pipeline.py").write_text("print('ok')\n", encoding="utf-8")
    transport = UploadTransport()
    EPPipelineClient()._upload_pipeline(
        transport, tmp_path, "/shared/pipelines/wxt/revision1", "revision1"
    )
    assert "chmod -R go-w,a+rX" in transport.command
