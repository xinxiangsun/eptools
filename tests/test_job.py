from pathlib import Path

from eptools.job import PipelineJob


class DummyClient:
    pass


def make_job():
    return PipelineJob(
        DummyClient(),
        job_id="00000000-0000-0000-0000-000000000001",
        pipeline="fxt",
        host_alias="server",
        remote_dir="/remote/job",
        local_dir=Path("/tmp/job"),
    )


def test_wait_returns_when_captcha_is_required(monkeypatch):
    job = make_job()
    monkeypatch.setattr(
        job,
        "status",
        lambda: {"state": "awaiting_captcha", "stage": "fxt_login"},
    )
    assert job.wait(poll_interval=0)["state"] == "awaiting_captcha"


def test_wait_returns_when_review_is_required(monkeypatch):
    job = make_job()
    monkeypatch.setattr(
        job,
        "status",
        lambda: {"state": "needs_review", "stage": "fxt_pileup"},
    )
    assert job.wait(poll_interval=0)["state"] == "needs_review"
