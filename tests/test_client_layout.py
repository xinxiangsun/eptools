import pytest

from eptools import EPPipelineClient


class UsernameTransport:
    def username(self):
        return "observer1"


def test_default_remote_layout_is_shared_and_absolute():
    client = EPPipelineClient()
    assert client.remote_install_roots == {
        "wxt": "/mnt/epdata_pipeline/software/eptools",
        "fxt": "/NFS/ep-pipeline/software/eptools",
    }
    assert client.remote_job_roots == {
        "wxt": "/mnt/epdata_pipeline/eptools-jobs",
        "fxt": "/NFS/ep-pipeline/jobs",
    }
    assert client._user_job_root(UsernameTransport(), "wxt") == (
        "/mnt/epdata_pipeline/eptools-jobs/observer1"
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
