from pathlib import Path
from contextlib import nullcontext
import io
import shlex
import sys

import pytest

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


def test_background_wait_leaves_challenge_for_interactive_client(monkeypatch):
    job = make_job()
    state = {"state": "awaiting_captcha", "challenge_id": "c" * 32}
    monkeypatch.setattr(job, "status", lambda: state)
    monkeypatch.delitem(sys.modules, "ipykernel", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert job.wait(0, ask_captcha=True) == state


@pytest.mark.parametrize("color", [True, False])
def test_ssh_prompt_renders_locally_even_with_forwarded_display(tmp_path, monkeypatch, color):
    from PIL import Image
    from eptools.job import _prompt_captcha

    class Console(io.StringIO):
        encoding = "utf-8"

    png = tmp_path / "challenge.png"
    image = Image.new("RGB", (2, 3), "black")
    image.putpixel((0, 1), (255, 255, 255))
    image.save(png)
    console = Console()
    monkeypatch.setattr(sys, "stderr", console)
    monkeypatch.delitem(sys.modules, "ipykernel", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("SSH_TTY", "/dev/pts/1")
    monkeypatch.setenv("TERM", "xterm-256color" if color else "dumb")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("webbrowser.open", lambda uri: pytest.fail("opened a remote browser"))
    monkeypatch.setattr("eptools.job.getpass", lambda prompt: "typed-answer")
    assert _prompt_captcha(png) == "typed-answer"
    output = console.getvalue()
    assert "typed-answer" not in output
    if color:
        assert "\033[38;2;0;0;0;48;2;255;255;255m▀" in output
        assert output.count("\033[0m") == 2
    else:
        assert "\033[" not in output and "@@" in output


def test_wait_returns_when_review_is_required(monkeypatch):
    job = make_job()
    monkeypatch.setattr(
        job,
        "status",
        lambda: {"state": "needs_review", "stage": "fxt_pileup"},
    )
    assert job.wait(poll_interval=0)["state"] == "needs_review"


def test_beta_resume_requires_approval_and_queues_before_launch(monkeypatch):
    job = make_job()

    class Transport:
        files = {
            "/remote/job/status.json": {
                "state": "needs_review", "stage": "fxt_pileup", "review_type": "saved_pileup",
            },
        }

        def get_json(self, name):
            return self.files[name]

        def put_json(self, content, name):
            self.files[name] = content

        def run(self, command):
            *_, queued, pending = shlex.split(command)
            self.files[pending] = self.files.pop(queued)

    transport = Transport()
    monkeypatch.setattr(job._client, "_transport", lambda host: nullcontext(transport), raising=False)
    launches = []

    def launch(transport, pipeline, remote_dir, resume):
        launches.append((pipeline, remote_dir, resume, transport.get_json("/remote/job/status.json")["state"]))

    monkeypatch.setattr(job._client, "_launch", launch, raising=False)
    with pytest.raises(ValueError, match=r"resume\(\) without"):
        job.resume("unneeded.csv")
    assert transport.get_json("/remote/job/status.json")["state"] == "needs_review"
    job.resume()
    assert launches == [("fxt", "/remote/job", True, "queued")]


def test_wait_only_prompts_once_per_challenge(monkeypatch, tmp_path):
    job = make_job()
    a, b = "a" * 32, "b" * 32
    states = iter([
        {"state": "running"},
        {"state": "awaiting_captcha", "challenge_id": a},
        {"state": "awaiting_captcha", "challenge_id": a},
        {"state": "downloading"},
        {"state": "awaiting_captcha", "challenge_id": b},
        {"state": "needs_review"},
    ])
    monkeypatch.setattr(job, "status", lambda: next(states))
    monkeypatch.setattr(job, "_captcha_image", lambda challenge: tmp_path / (challenge + ".png"))
    answers = []
    monkeypatch.setattr(job, "provide_captcha",
                        lambda answer, *, challenge_id: answers.append((challenge_id, answer)))
    state = job.wait(0, ask_captcha=lambda path: path.stem[0])
    assert state["state"] == "needs_review"
    assert answers == [(a, "a"), (b, "b")]


def test_pending_code_cannot_answer_new_challenge(monkeypatch):
    job = make_job()

    class Transport:
        def get_json(self, name):
            return {"state": "awaiting_captcha", "challenge_id": "b" * 32}

    monkeypatch.setattr(job._client, "_transport", lambda host: nullcontext(Transport()), raising=False)
    with pytest.raises(RuntimeError, match="expired"):
        job.provide_captcha("1234", challenge_id="a" * 32)


def test_invalid_download_does_not_replace_local_results(tmp_path, monkeypatch):
    job = make_job()
    old = tmp_path / "artifacts/data.csv"
    old.parent.mkdir()
    old.write_bytes(b"saved result")

    class Transport:
        relative = "artifacts/data.csv"

        def exists(self, path):
            return True

        def get_json(self, path):
            return {"files": [{"path": self.relative, "sha256": "0" * 64}]}

        def get_file(self, remote, target):
            target.write_bytes(b"truncated")

    transport = Transport()
    monkeypatch.setattr(job._client, "_transport", lambda host: nullcontext(transport), raising=False)
    with pytest.raises(IOError, match="Checksum"):
        job.download(str(tmp_path))
    assert old.read_bytes() == b"saved result"
    assert list(old.parent.iterdir()) == [old]
    transport.relative = "artifacts/../../unexpected"
    with pytest.raises(ValueError, match="Unsafe"):
        job.download(str(tmp_path))
