"""Remote job handle returned by EPPipelineClient."""

from __future__ import annotations

import getpass
import hashlib
import os
import posixpath
import re
import shlex
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Union


_WAIT_RETURNS = {
    "awaiting_captcha",
    "needs_review",
    "completed",
    "failed",
    "cancelled",
}


class PipelineJob:
    def __init__(self, client, job_id: str, pipeline: str, host_alias: str, remote_dir: str, local_dir: Path):
        self._client = client
        self.job_id = job_id
        self.pipeline = pipeline
        self.host_alias = host_alias
        self.remote_dir = remote_dir
        self.local_dir = local_dir

    def status(self) -> Dict[str, Any]:
        with self._client._transport(self.host_alias) as transport:
            path = posixpath.join(self.remote_dir, "status.json")
            if not transport.exists(path):
                return {"job_id": self.job_id, "state": "queued"}
            return transport.get_json(path)

    def config(self, key: Optional[str] = None) -> Any:
        """Read this job's saved settings or one dotted configuration key."""
        return self._client.config(self.pipeline, key, job_id=self.job_id)

    def wait(
        self, poll_interval: float = 10.0, timeout: Optional[float] = None, *,
        ask_captcha: Union[bool, Callable[[Path], str]] = False,
    ) -> Dict[str, Any]:
        """Wait for completion or review. Times are in seconds.

        By default a login challenge returns awaiting_captcha. Pass True
        to prompt in a notebook or terminal, or a callable taking the local
        PNG path and returning the user's answer. A headless SSH terminal
        displays the challenge inline. Without a terminal or notebook the
        default prompt returns awaiting_captcha for an interactive client.
        """
        started = time.monotonic()
        answered = None
        while True:
            status = self.status()
            if status.get("state") == "awaiting_captcha" and ask_captcha:
                challenge = status.get("challenge_id")
                if not challenge:  # Older runners expose images only via download().
                    return status
                if not callable(ask_captcha) and "ipykernel" not in sys.modules:
                    if not (sys.stdin and sys.stdin.isatty() and sys.stderr and sys.stderr.isatty()):
                        return status
                if challenge != answered:
                    image = self._captcha_image(challenge)
                    try:
                        answer = ask_captcha(image) if callable(ask_captcha) else _prompt_captcha(image)
                    finally:
                        image.unlink(missing_ok=True)
                    self.provide_captcha(answer, challenge_id=challenge)
                    answered = challenge
            elif status.get("state") in _WAIT_RETURNS:
                return status
            if timeout is not None and time.monotonic() - started > timeout:
                raise TimeoutError(f"Timed out waiting for job {self.job_id}")
            time.sleep(poll_interval)

    def _captcha_image(self, challenge: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", challenge):
            raise ValueError("Invalid login challenge ID")
        relative = f"artifacts/captcha/{challenge}.png"
        with self._client._transport(self.host_alias) as transport:
            manifest = transport.get_json(posixpath.join(self.remote_dir, "manifest.json"))
            entry = next((item for item in manifest["files"] if item["path"] == relative), None)
            if entry is None:
                raise RuntimeError("Login challenge expired or replaced")
            data = transport.get_bytes(posixpath.join(self.remote_dir, relative))
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise IOError("Captcha image checksum mismatch")
        with tempfile.NamedTemporaryFile(prefix="eptools-", suffix=".png", delete=False) as image:
            image.write(data)
        return Path(image.name)

    def provide_captcha(self, code: str, *, challenge_id: Optional[str] = None) -> None:
        """Answer the current EP login challenge without logging the code."""
        if not isinstance(code, str) or not code.strip() or len(code.strip()) > 32 or not code.isprintable():
            raise ValueError("Captcha code must contain 1-32 characters")
        code = code.strip()
        with self._client._transport(self.host_alias) as transport:
            status = transport.get_json(posixpath.join(self.remote_dir, "status.json"))
            current = status.get("challenge_id")
            if status.get("state") != "awaiting_captcha" or (challenge_id and current != challenge_id):
                raise RuntimeError("Login challenge expired or replaced. Check job.status().")
            if current and not re.fullmatch(r"[0-9a-f]{32}", current):
                raise ValueError("Invalid login challenge ID")
            name = f"captcha-{current}.txt" if current else "captcha.txt"
            remote = posixpath.join(self.remote_dir, "control", name)
            pending = remote + "." + uuid.uuid4().hex
            transport.put_bytes((code + "\n").encode("utf-8"), pending, mode=0o600)
            transport.run(f"mv -f -- {shlex.quote(pending)} {shlex.quote(remote)}")

    def resume(self, review_file: Optional[str] = None) -> None:
        with self._client._transport(self.host_alias) as transport:
            status_path = posixpath.join(self.remote_dir, "status.json")
            previous = transport.get_json(status_path)
            retry_resume = previous.get("state") == "queued" and previous.get("stage") == "resume"
            if previous.get("state") != "needs_review" and not retry_resume:
                raise RuntimeError("The job must be awaiting review before resuming")
            if review_file and previous.get("review_type") == "saved_pileup":
                raise ValueError("Call resume() without a review file to approve the saved pile-up review")
            if review_file:
                local = Path(review_file).expanduser().resolve()
                if not local.is_file():
                    raise FileNotFoundError(local)
                transport.put_file(
                    local,
                    posixpath.join(self.remote_dir, "control", "review_file" + local.suffix),
                    mode=0o600,
                )
            transport.put_json(
                {"resume": True},
                posixpath.join(self.remote_dir, "control", "continue.json"),
            )
            queued = status_path + ".resume-" + uuid.uuid4().hex
            transport.put_json({**previous, "state": "queued", "stage": "resume"}, queued)
            transport.run(f"mv -f -- {shlex.quote(queued)} {shlex.quote(status_path)}")
            self._client._launch(transport, self.pipeline, self.remote_dir, resume=True)

    def download(self, destination: Optional[str] = None) -> Path:
        target = Path(destination).expanduser().resolve() if destination else self.local_dir
        manifest_path = posixpath.join(self.remote_dir, "manifest.json")
        with self._client._transport(self.host_alias) as transport:
            if not transport.exists(manifest_path):
                raise RuntimeError("Result manifest is not available yet")
            manifest = transport.get_json(manifest_path)
            for item in manifest.get("files", []):
                relative = item["path"]
                local = target / relative
                if (not relative.startswith(("logs/", "artifacts/")) or
                        ".." in Path(relative).parts or target not in local.resolve().parents):
                    raise ValueError(f"Unsafe path in remote manifest: {relative}")
                if local.exists() and _sha256(local) == item["sha256"]:
                    continue
                local.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=local.parent, delete=False) as handle:
                    pending = Path(handle.name)
                try:
                    transport.get_file(posixpath.join(self.remote_dir, relative), pending)
                    if _sha256(pending) != item["sha256"]:
                        raise IOError(f"Checksum mismatch after downloading {relative}")
                    pending.replace(local)
                finally:
                    pending.unlink(missing_ok=True)
        return target


def _prompt_captcha(image: Path) -> str:
    """Display the challenge on the user's current interactive connection."""
    handle = None
    if "ipykernel" in sys.modules:
        from IPython.display import Image, display
        # Send image bytes to the notebook frontend, even on a different host.
        handle = display(Image(data=image.read_bytes(), format="png"), display_id=True)
    else:
        print(f"EP verification image: {image}", file=sys.stderr)
        remote = os.environ.get("SSH_TTY") or os.environ.get("SSH_CONNECTION")
        desktop = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or sys.platform in ("darwin", "win32")
        opened = False
        if desktop and not remote:
            import webbrowser
            try:
                opened = webbrowser.open(image.as_uri())
            except webbrowser.Error:
                opened = False
        if not opened:
            _terminal_image(image)
    try:
        # IPykernel routes getpass to the active frontend for each cell.
        return getpass.getpass("EP verification code: ")
    finally:
        if handle is not None:
            handle.update({"text/plain": "EP verification image cleared."}, raw=True)


def _terminal_image(path: Path) -> None:
    """Render a PNG for a human reader, using two image rows per terminal row."""
    from PIL import Image

    try:
        columns, lines = os.get_terminal_size(sys.stderr.fileno())
    except (AttributeError, OSError):
        columns, lines = 80, 24
    bounds = max(1, (columns or 80) - 1), max(2, ((lines or 24) - 5) * 2)
    with Image.open(path, formats=["PNG"]) as original:
        original.thumbnail(bounds, Image.Resampling.LANCZOS)
        rgba = original.convert("RGBA")
        image = Image.new("RGB", rgba.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))
    color = (os.environ.get("TERM") not in ("dumb", "vt100") and "NO_COLOR" not in os.environ
             and (sys.stderr.encoding or "").lower() in ("utf8", "utf-8"))
    if not color:
        ramp = "@%#*+=-:. "
        gray = image.convert("L").resize((image.width, (image.height + 1) // 2), Image.Resampling.BOX)
        for y in range(gray.height):
            print("".join(ramp[gray.getpixel((x, y)) * len(ramp) // 256] for x in range(gray.width)),
                  file=sys.stderr)
        return
    pixels = image.load()
    for y in range(0, image.height, 2):
        row = []
        for x in range(image.width):
            top = pixels[x, y]
            bottom = pixels[x, min(y + 1, image.height - 1)]
            row.append("\033[38;2;%d;%d;%d;48;2;%d;%d;%dm▀" % (top + bottom))
        print("".join(row) + "\033[0m", file=sys.stderr)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
