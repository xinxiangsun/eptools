import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from eptools import EPPipelineClient, HostProfile


class UsernameTransport:
    def username(self):
        return "observer1"


class LocalDeployment(UsernameTransport):
    """Exercise the real archive and activation command under pytest's temporary root."""

    def __init__(self, root):
        self.root = root

    def exists(self, path):
        return Path(path).exists()

    def get_bytes(self, path):
        return Path(path).read_bytes()

    def mkdir(self, path, mode):
        directory = Path(path)
        assert directory.is_relative_to(self.root)
        directory.mkdir(exist_ok=True, parents=True)
        directory.chmod(mode)

    def put_file(self, local_path, remote_path, mode):
        assert Path(remote_path).is_relative_to(self.root)
        assert mode == 0o600
        shutil.copyfile(local_path, remote_path)

    def run(self, command):
        assert str(self.root) in command
        subprocess.run(["sh", "-c", command], check=True)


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


@pytest.mark.parametrize("instrument", ["fxt", "wxt"])
def test_deployment_pins_scripts_and_submission_checks_real_bytes(tmp_path, instrument):
    local = tmp_path / "source"
    local.mkdir()
    (local / "config.json").write_text("{}")
    root = tmp_path / "software"
    root.mkdir()
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    client = EPPipelineClient(
        remote_install_roots=dict.fromkeys(("wxt", "fxt"), str(root)),
        remote_job_roots=dict.fromkeys(("wxt", "fxt"), str(jobs)),
        local_pipeline_roots={instrument: str(local)},
    )
    transport = LocalDeployment(tmp_path)
    first = client._ensure_remote_context(transport, instrument, force=True)
    active = root / "pipelines" / instrument / "CURRENT"
    assert not (Path(first["pipeline_root"]).stat().st_mode & 0o222)
    assert not (Path(first["runner"]).stat().st_mode & 0o222)
    assert (root / "bin/runner.py").resolve() == Path(first["runner"])
    (local / "config.json").write_text('{"new": true}')
    assert client._ensure_remote_context(transport, instrument, force=False) == first
    second = client._ensure_remote_context(transport, instrument, force=True)
    assert second["revision"] != first["revision"]
    assert active.read_text().strip() == second["revision"]
    assert (Path(first["pipeline_root"]) / "config.json").read_text() == "{}"
    assert client._ensure_remote_context(transport, instrument, force=True) == second
    for name in (["runner.py", "wxt-init.sh"] if instrument == "wxt" else ["runner.py"]):
        path = root / "bin" / name
        saved = path.read_bytes()
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        path.write_bytes(saved + b"\n")
        with pytest.raises(RuntimeError, match=name):
            client._ensure_remote_context(transport, instrument, force=False)
        path.write_bytes(saved)
    marker = root / "bin/runner.py.sha256"
    marker.chmod(0o600)
    marker.write_text("not-this-release")
    with pytest.raises(RuntimeError, match="runner.py"):
        client._ensure_remote_context(transport, instrument, force=False)


def test_deployment_requires_an_explicit_local_checkout():
    client = EPPipelineClient()
    assert client.local_pipeline_roots == {}
    with pytest.raises(ValueError, match="local_pipeline_roots"):
        client._ensure_remote_context(None, "wxt", force=True)


def test_interrupted_switch_restores_active_runner_and_snapshot(tmp_path, monkeypatch):
    from eptools import client as module

    root = tmp_path / "shared"
    (root / "bin").mkdir(parents=True)
    base = root / "pipelines" / "wxt"
    base.mkdir(parents=True)
    (base / "CURRENT").write_text("previous\n")
    for name in ("runner.py", "runner.py.sha256", "wxt-init.sh", "wxt-init.sh.sha256"):
        (root / "bin" / name).write_text("previous " + name)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "config.json").write_text("{}")
    activate = module._activate_snapshot

    def interrupted(*args):
        return activate(*args).replace('mv -Tf "$stage/runner.py.sha256"', 'exit 42\nmv -Tf "$stage/runner.py.sha256"')

    monkeypatch.setattr(module, "_activate_snapshot", interrupted)
    with pytest.raises(subprocess.CalledProcessError) as result:
        EPPipelineClient()._upload_pipeline(LocalDeployment(tmp_path), checkout, str(base / "new"), "new")
    assert result.value.returncode == 42
    assert (base / "CURRENT").read_text() == "previous\n"
    for name in ("runner.py", "runner.py.sha256", "wxt-init.sh", "wxt-init.sh.sha256"):
        assert (root / "bin" / name).read_text() == "previous " + name
