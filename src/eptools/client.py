"""High-level eptools client."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shlex
import subprocess
import tarfile
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Union

from .job import PipelineJob
from .models import FXTSource, HostProfile, WXTSource, normalize_local_root
from .transport import SSHTransport


class EPPipelineClient:
    """Submit isolated WXT/FXT jobs to the configured SSH servers."""

    def __init__(
        self,
        ssh_username: Optional[str] = None,
        ssh_password: Optional[str] = None,
        ssh_key: Optional[str] = None,
        ep_username: Optional[str] = None,
        ep_password: Optional[str] = None,
        hosts: Optional[Mapping[str, Union[str, HostProfile]]] = None,
        local_root: str = "~/research/eptools-results",
        local_pipeline_roots: Optional[Mapping[str, str]] = None,
        remote_base: str = ".eptools",
        auto_deploy: bool = True,
        fxt_image: str = "ep-fxt-pipeline:v1.30",
    ) -> None:
        host_values = dict(hosts or {"wxt": "epserver", "fxt": "server"})
        self.hosts: Dict[str, HostProfile] = {}
        for pipeline in ("wxt", "fxt"):
            value = host_values.get(pipeline)
            if value is None:
                raise ValueError(f"Missing host mapping for {pipeline}")
            if isinstance(value, HostProfile):
                profile = value
            else:
                profile = HostProfile(alias=str(value))
            self.hosts[pipeline] = HostProfile(
                alias=profile.alias,
                hostname=profile.hostname,
                port=profile.port,
                username=profile.username or ssh_username,
                key_filename=profile.key_filename or ssh_key,
            )
        self.ssh_password = ssh_password
        self.ep_username = ep_username
        self.ep_password = ep_password
        self.local_root = normalize_local_root(local_root)
        roots = local_pipeline_roots or {
            "wxt": "/home/xinxiang/research/EFXT_WXT_data_processing",
            "fxt": "/home/xinxiang/research/EFXT_FXT_data_processing",
        }
        self.local_pipeline_roots = {key: Path(value).expanduser().resolve() for key, value in roots.items()}
        self.remote_base = remote_base.strip("/")
        self.auto_deploy = auto_deploy
        self.fxt_image = fxt_image
        self._remote_context: Dict[str, Dict[str, str]] = {}

    def _transport(self, host_alias: str) -> SSHTransport:
        profile = next(item for item in self.hosts.values() if item.alias == host_alias)
        return SSHTransport(profile, password=self.ssh_password)

    def submit_wxt(
        self,
        source: WXTSource,
        *,
        review_regions: bool = False,
        clobber: bool = False,
        options: Optional[Mapping[str, Any]] = None,
    ) -> PipelineJob:
        return self._submit(
            "wxt",
            source.to_dict(),
            {"review_regions": review_regions, "clobber": clobber, **dict(options or {})},
        )

    def submit_fxt(
        self,
        source: FXTSource,
        *,
        review_pileup: str = "if_bright",
        options: Optional[Mapping[str, Any]] = None,
    ) -> PipelineJob:
        if review_pileup not in {"if_bright", "always", "never"}:
            raise ValueError("review_pileup must be if_bright, always, or never")
        if not self.ep_username or not self.ep_password:
            raise ValueError("EP data-center username and password are required for FXT download")
        return self._submit(
            "fxt",
            source.to_dict(),
            {"review_pileup": review_pileup, "fxt_image": self.fxt_image, **dict(options or {})},
        )

    def submit(self, pipeline: str, source, **kwargs) -> PipelineJob:
        if pipeline == "wxt":
            return self.submit_wxt(source, **kwargs)
        if pipeline == "fxt":
            return self.submit_fxt(source, **kwargs)
        raise ValueError("pipeline must be 'wxt' or 'fxt'")

    def deploy(self, pipelines: Sequence[str] = ("wxt", "fxt")) -> Dict[str, str]:
        deployed: Dict[str, str] = {}
        for pipeline in pipelines:
            if pipeline not in self.hosts:
                raise ValueError(f"Unknown pipeline: {pipeline}")
            with self._transport(self.hosts[pipeline].alias) as transport:
                context = self._ensure_remote_context(transport, pipeline, force=True)
                deployed[pipeline] = context["pipeline_root"]
        return deployed

    def attach(self, job_id: str, pipeline: str) -> PipelineJob:
        """Reconnect to a previously submitted job."""
        try:
            uuid.UUID(job_id)
        except ValueError as exc:
            raise ValueError("job_id must be a UUID") from exc
        if pipeline not in self.hosts:
            raise ValueError("pipeline must be 'wxt' or 'fxt'")
        host = self.hosts[pipeline]
        with self._transport(host.alias) as transport:
            remote_dir = posixpath.join(transport.home(), self.remote_base, "jobs", job_id)
            if not transport.exists(posixpath.join(remote_dir, "request.json")):
                raise FileNotFoundError(f"Remote job does not exist: {job_id}")
        return PipelineJob(
            self, job_id, pipeline, host.alias, remote_dir,
            self.local_root / job_id,
        )

    def _submit(self, pipeline: str, source: Dict[str, Any], options: Dict[str, Any]) -> PipelineJob:
        job_id = str(uuid.uuid4())
        host = self.hosts[pipeline]
        with self._transport(host.alias) as transport:
            context = self._ensure_remote_context(transport, pipeline, force=False)
            remote_dir = posixpath.join(context["home"], self.remote_base, "jobs", job_id)
            transport.mkdir(posixpath.join(remote_dir, "control"))
            request = {
                "schema_version": 1,
                "job_id": job_id,
                "pipeline": pipeline,
                "source": source,
                "options": options,
                "deployment": {
                    "pipeline_root": context["pipeline_root"],
                    "pipeline_revision": context["revision"],
                },
            }
            transport.put_json(request, posixpath.join(remote_dir, "request.json"))
            if pipeline == "fxt":
                transport.put_json(
                    {"ep_username": self.ep_username, "ep_password": self.ep_password},
                    posixpath.join(remote_dir, "private", "secrets.json"),
                )
            self._launch(transport, remote_dir, resume=False)

        local_dir = self.local_root / source["name"] / job_id
        return PipelineJob(self, job_id, pipeline, host.alias, remote_dir, local_dir)

    def _ensure_remote_context(self, transport: SSHTransport, pipeline: str, force: bool) -> Dict[str, str]:
        cache_key = f"{transport.profile.alias}:{pipeline}"
        if not force and cache_key in self._remote_context:
            return self._remote_context[cache_key]
        home = transport.home()
        base = posixpath.join(home, self.remote_base)
        runner_local = Path(__file__).with_name("_server_runner.py")
        runner_remote = posixpath.join(base, "bin", "runner.py")
        local_runner_sha = _sha256_file(runner_local)
        runner_marker = runner_remote + ".sha256"
        remote_runner_sha = transport.get_bytes(runner_marker).decode().strip() if transport.exists(runner_marker) else ""
        if force or remote_runner_sha != local_runner_sha:
            transport.put_file(runner_local, runner_remote, mode=0o700)
            transport.put_bytes((local_runner_sha + "\n").encode(), runner_marker, mode=0o600)

        local_root = self.local_pipeline_roots[pipeline]
        if not local_root.is_dir():
            raise FileNotFoundError(f"Local {pipeline.upper()} pipeline is missing: {local_root}")
        revision = _revision(local_root)
        pipeline_remote = posixpath.join(base, "pipelines", pipeline, revision)
        marker = posixpath.join(pipeline_remote, ".eptools-deployed")
        if force or not transport.exists(marker):
            if not self.auto_deploy and not force:
                raise RuntimeError(
                    f"{pipeline.upper()} pipeline revision {revision} is not deployed; "
                    "call client.deploy() or set auto_deploy=True"
                )
            self._upload_pipeline(transport, local_root, pipeline_remote, revision)
        context = {
            "home": home,
            "runner": runner_remote,
            "pipeline_root": pipeline_remote,
            "revision": revision,
        }
        self._remote_context[cache_key] = context
        return context

    def _upload_pipeline(self, transport: SSHTransport, root: Path, remote_root: str, revision: str) -> None:
        with tempfile.TemporaryDirectory(prefix="eptools-deploy-") as tmp:
            archive = Path(tmp) / "pipeline.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                for path in root.rglob("*"):
                    relative = path.relative_to(root)
                    if _excluded(relative):
                        continue
                    tar.add(path, arcname=str(relative), recursive=False)
            remote_archive = remote_root + ".tar.gz"
            transport.put_file(archive, remote_archive, mode=0o600)
            command = (
                f"mkdir -p {shlex.quote(remote_root)} && "
                f"tar -xzf {shlex.quote(remote_archive)} -C {shlex.quote(remote_root)} && "
                f"printf '%s\\n' {shlex.quote(revision)} > {shlex.quote(posixpath.join(remote_root, '.eptools-deployed'))} && "
                f"rm -f {shlex.quote(remote_archive)}"
            )
            transport.exec(command)

    def _launch(self, transport: SSHTransport, remote_dir: str, resume: bool) -> None:
        home = transport.home()
        runner = posixpath.join(home, self.remote_base, "bin", "runner.py")
        mode = "resume" if resume else "run"
        launch_log = posixpath.join(remote_dir, "runner-launch.log")
        command = (
            f"nohup python3 {shlex.quote(runner)} {mode} --job-dir {shlex.quote(remote_dir)} "
            f"> {shlex.quote(launch_log)} 2>&1 < /dev/null &"
        )
        transport.exec(command)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _revision(root: Path) -> str:
    try:
        commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        dirty = subprocess.run(["git", "-C", str(root), "diff", "--quiet"]).returncode != 0
        return commit[:12] + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return _tree_digest(root)[:12]


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root)
        if _excluded(relative):
            continue
        digest.update(str(relative).encode())
        digest.update(_sha256_file(path).encode())
    return digest.hexdigest()


def _excluded(relative: Path) -> bool:
    blocked = {".git", "__pycache__", ".pytest_cache", "results", "data", "login_debug"}
    return any(part in blocked for part in relative.parts) or relative.suffix in {".pyc", ".pyo"}
