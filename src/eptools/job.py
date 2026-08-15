"""Remote job handle returned by EPPipelineClient."""

from __future__ import annotations

import hashlib
import posixpath
import time
from pathlib import Path
from typing import Any, Dict, Optional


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

    def wait(self, poll_interval: float = 10.0, timeout: Optional[float] = None) -> Dict[str, Any]:
        started = time.monotonic()
        while True:
            status = self.status()
            if status.get("state") in _WAIT_RETURNS:
                return status
            if timeout is not None and time.monotonic() - started > timeout:
                raise TimeoutError(f"Timed out waiting for job {self.job_id}")
            time.sleep(poll_interval)

    def provide_captcha(self, code: str) -> None:
        code = str(code).strip()
        if not code or len(code) > 32:
            raise ValueError("Captcha code must contain 1-32 characters")
        remote = posixpath.join(self.remote_dir, "control", "captcha.txt")
        with self._client._transport(self.host_alias) as transport:
            transport.put_bytes((code + "\n").encode("utf-8"), remote, mode=0o600)

    def resume(self, review_file: Optional[str] = None) -> None:
        with self._client._transport(self.host_alias) as transport:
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
                if local.exists() and _sha256(local) == item["sha256"]:
                    continue
                transport.get_file(posixpath.join(self.remote_dir, relative), local)
                if _sha256(local) != item["sha256"]:
                    raise IOError(f"Checksum mismatch after downloading {relative}")
        return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
