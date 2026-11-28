"""High-level eptools client."""

from __future__ import annotations

import ast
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
from .models import (
    FXTSource, HostProfile, WXTObservation, WXTSource, _is_blank, normalize_local_root,
)
from .transport import SSHTransport


DEFAULT_REMOTE_INSTALL_ROOTS = {
    "wxt": "/mnt/eptools/software",
    "fxt": "/NFS/ep-pipeline/software/eptools",
}

DEFAULT_REMOTE_JOB_ROOTS = {
    "wxt": "/mnt/eptools/jobs",
    "fxt": "/NFS/ep-pipeline/jobs",
}

_EFXT_COLUMNS = {
    "wxt": {"T0_GCN": "t0", "pos_error": "position_error", "GRB": "is_grb", "GBM_cover": "gbm_cover"},
    "fxt": {"T0": "t0", "best_ra": "ra", "best_dec": "dec"},
}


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
        remote_base: Optional[str] = None,
        auto_deploy: bool = False,
        fxt_image: str = "ep-fxt-pipeline:v2.0",
        remote_install_roots: Optional[Mapping[str, str]] = None,
        remote_job_roots: Optional[Mapping[str, str]] = None,
    ) -> None:
        if remote_base is not None:
            raise ValueError(
                "remote_base is no longer supported because it deploys into a personal home; "
                "use remote_install_roots and remote_job_roots with absolute shared paths"
            )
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
                password=profile.password,
            )
        self.ssh_password = ssh_password
        self.ep_username = ep_username
        self.ep_password = ep_password
        self.local_root = normalize_local_root(local_root)
        self.local_pipeline_roots = {
            key: Path(value).expanduser().resolve()
            for key, value in (local_pipeline_roots or {}).items()
        }
        self.remote_install_roots = _validate_remote_roots(
            "remote_install_roots", remote_install_roots or DEFAULT_REMOTE_INSTALL_ROOTS
        )
        self.remote_job_roots = _validate_remote_roots(
            "remote_job_roots", remote_job_roots or DEFAULT_REMOTE_JOB_ROOTS
        )
        self.auto_deploy = auto_deploy
        self.fxt_image = fxt_image

    def _transport(self, host_alias: str) -> SSHTransport:
        profile = next(item for item in self.hosts.values() if item.alias == host_alias)
        password = self.ssh_password if profile.password is None else profile.password
        return SSHTransport(profile, password=password)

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

    @staticmethod
    def parameters(pipeline: str, **values: Any) -> Union[WXTSource, FXTSource]:
        """Validate source parameters locally. Coordinates are in degrees and t0 is ISO UTC.

        Accepts EFXT catalog columns or public model field names. Optional
        metadata accepts None or a blank string. nH_Galactic is in 10^22 cm^-2.
        """
        if pipeline not in _EFXT_COLUMNS:
            raise ValueError("pipeline must be 'wxt' or 'fxt'")
        aliases = {"nH_Galactic": "nh_galactic", "z": "redshift", **_EFXT_COLUMNS[pipeline]}
        for column, field in aliases.items():
            if column in values:
                if field in values:
                    raise ValueError(f"Use either {column} or {field}")
                values[field] = values.pop(column)

        for field in ("position_error", "nh_galactic", "redshift"):
            if field in values:
                value = values[field]
                values[field] = None if _is_blank(value) else float(value)
        for field in ("auto_obs", "is_grb", "gbm_cover"):
            if field in values:
                values[field] = _catalog_flag(field, values[field])

        if pipeline == "wxt":
            observations = values.pop("observations", None)
            if "obs_id" in values or "cmos_id" in values:
                if not _is_blank(observations):
                    raise ValueError("Use either observations or obs_id and cmos_id")
                obs_ids = _catalog_ids(values.pop("obs_id", None), "obs_id")
                cmos_ids = _catalog_ids(values.pop("cmos_id", None), "cmos_id")
                if len(obs_ids) != len(cmos_ids):
                    raise ValueError("obs_id and cmos_id must have the same length")
                roles = ["pointed"] * len(obs_ids)
                if values.get("auto_obs") and len(obs_ids) >= 3:
                    roles = ["pre_pointed"] * (len(obs_ids) - 2) + ["post_pointed"] * 2
                observations = [
                    WXTObservation(obs_id, cmos_id, role)
                    for obs_id, cmos_id, role in zip(obs_ids, cmos_ids, roles)
                ]
            return WXTSource(
                observations=[
                    item if isinstance(item, WXTObservation) else WXTObservation(**item)
                    for item in (() if _is_blank(observations) else observations)
                ],
                **values,
            )
        return FXTSource(**values)

    def submit(
        self,
        pipeline: Union[str, WXTSource, FXTSource],
        source: Optional[Union[WXTSource, FXTSource]] = None,
        **kwargs,
    ) -> PipelineJob:
        """Submit prepared parameters, or pass an explicit pipeline and source."""
        if source is None and isinstance(pipeline, (WXTSource, FXTSource)):
            source = pipeline
            pipeline = "wxt" if isinstance(source, WXTSource) else "fxt"
        if source is None:
            raise TypeError("submit requires prepared source parameters")
        if pipeline == "wxt":
            return self.submit_wxt(source, **kwargs)
        if pipeline == "fxt":
            return self.submit_fxt(source, **kwargs)
        raise ValueError("pipeline must be 'wxt' or 'fxt'")

    def status(
        self, job: Union[PipelineJob, str], *, pipeline: Optional[str] = None
    ) -> Dict[str, Any]:
        """Return the current remote status. A job ID requires its pipeline name."""
        return self._job_handle(job, pipeline).status()

    def download(
        self,
        job: Union[PipelineJob, str],
        destination: Optional[str] = None,
        *,
        pipeline: Optional[str] = None,
    ) -> Path:
        """Download the manifest's files and return the local directory."""
        return self._job_handle(job, pipeline).download(destination)

    def _job_handle(self, job: Union[PipelineJob, str], pipeline: Optional[str]) -> PipelineJob:
        if isinstance(job, PipelineJob):
            if pipeline is not None and pipeline != job.pipeline:
                raise ValueError(f"Job {job.job_id} belongs to the {job.pipeline} pipeline")
            return job
        if pipeline is None:
            raise ValueError("pipeline is required when using a job ID")
        return self.attach(job, pipeline)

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
            remote_dir = posixpath.join(self._user_job_root(transport, pipeline), job_id)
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
            transport.mkdir(context["user_job_root"], mode=0o700)
            remote_dir = posixpath.join(context["user_job_root"], job_id)
            transport.mkdir(remote_dir, mode=0o700)
            transport.mkdir(posixpath.join(remote_dir, "control"), mode=0o700)
            request = {
                "schema_version": 1,
                "job_id": job_id,
                "pipeline": pipeline,
                "source": source,
                "options": options,
                "deployment": {
                    "pipeline_root": context["pipeline_root"],
                    "pipeline_revision": context["revision"],
                    "wxt_init_script": context.get("wxt_init_script"),
                },
            }
            transport.put_json(request, posixpath.join(remote_dir, "request.json"))
            if pipeline == "fxt":
                transport.mkdir(posixpath.join(remote_dir, "private"), mode=0o700)
                transport.put_json(
                    {"ep_username": self.ep_username, "ep_password": self.ep_password},
                    posixpath.join(remote_dir, "private", "secrets.json"),
                )
            self._launch(transport, pipeline, remote_dir, resume=False)

        local_dir = self.local_root / source["name"] / job_id
        return PipelineJob(self, job_id, pipeline, host.alias, remote_dir, local_dir)

    def _ensure_remote_context(self, transport: SSHTransport, pipeline: str, force: bool) -> Dict[str, str]:
        can_deploy = force or self.auto_deploy
        local_root = None
        if can_deploy:
            local_root = self.local_pipeline_roots.get(pipeline)
            if local_root is None:
                raise ValueError(f"Deployment requires local_pipeline_roots[{pipeline!r}]")
            if not local_root.is_dir():
                raise FileNotFoundError(f"Local {pipeline.upper()} pipeline directory is missing: {local_root}")
        install_root = self.remote_install_roots[pipeline]
        job_base = self.remote_job_roots[pipeline]
        username = _safe_username(transport.username())
        user_job_root = posixpath.join(job_base, username)
        if not transport.exists(install_root):
            raise RuntimeError(
                f"Shared install root does not exist on {transport.profile.alias}: {install_root}"
            )
        if not transport.exists(job_base):
            raise RuntimeError(
                f"Shared job root does not exist on {transport.profile.alias}: {job_base}"
            )
        if can_deploy:
            transport.mkdir(install_root, mode=0o2755)
            transport.mkdir(posixpath.join(install_root, "bin"), mode=0o2755)
            transport.mkdir(posixpath.join(install_root, "pipelines"), mode=0o2755)
            transport.mkdir(posixpath.join(install_root, "pipelines", pipeline), mode=0o2755)
        runner_local = Path(__file__).with_name("_server_runner.py")
        runner_remote = posixpath.join(install_root, "bin", "runner.py")
        local_runner_sha = _sha256_file(runner_local)
        runner_marker = runner_remote + ".sha256"
        remote_runner_sha = transport.get_bytes(runner_marker).decode().strip() if transport.exists(runner_marker) else ""
        if force or remote_runner_sha != local_runner_sha:
            if not self.auto_deploy and not force:
                raise RuntimeError(
                    "The shared eptools runner is missing or outdated; ask the maintainer "
                    "to call client.deploy(), or use auto_deploy=True with maintainer access"
                )
            transport.put_file(runner_local, runner_remote, mode=0o755)
            transport.put_bytes((local_runner_sha + "\n").encode(), runner_marker, mode=0o644)

        wxt_init_script = ""
        if pipeline == "wxt":
            init_local = Path(__file__).with_name("_wxt_init.sh")
            wxt_init_script = posixpath.join(install_root, "bin", "wxt-init.sh")
            init_marker = wxt_init_script + ".sha256"
            local_init_sha = _sha256_file(init_local)
            remote_init_sha = transport.get_bytes(init_marker).decode().strip() if transport.exists(init_marker) else ""
            if force or remote_init_sha != local_init_sha:
                if not self.auto_deploy and not force:
                    raise RuntimeError(
                        "The shared WXT initialization script is missing or outdated; "
                        "ask the maintainer to call client.deploy()"
                    )
                transport.put_file(init_local, wxt_init_script, mode=0o755)
                transport.put_bytes((local_init_sha + "\n").encode(), init_marker, mode=0o644)

        current_marker = posixpath.join(install_root, "pipelines", pipeline, "CURRENT")
        if local_root is not None:
            revision = _revision(local_root)
        elif transport.exists(current_marker):
            revision = transport.get_bytes(current_marker).decode().strip()
            if not revision or "/" in revision or revision in {".", ".."}:
                raise RuntimeError(f"Invalid shared {pipeline.upper()} CURRENT revision marker")
        else:
            raise RuntimeError(
                f"No shared {pipeline.upper()} deployment is selected; "
                "ask the maintainer to call client.deploy()"
            )
        pipeline_remote = posixpath.join(install_root, "pipelines", pipeline, revision)
        marker = posixpath.join(pipeline_remote, ".eptools-deployed")
        if force or not transport.exists(marker):
            if local_root is None:
                raise RuntimeError(
                    f"{pipeline.upper()} pipeline revision {revision} is not deployed; "
                    "call client.deploy() or set auto_deploy=True"
                )
            self._upload_pipeline(transport, local_root, pipeline_remote, revision)
        return {
            "install_root": install_root,
            "user_job_root": user_job_root,
            "runner": runner_remote,
            "pipeline_root": pipeline_remote,
            "revision": revision,
            "wxt_init_script": wxt_init_script,
        }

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
            transport.put_file(archive, remote_archive, mode=0o644)
            command = (
                f"mkdir -p {shlex.quote(remote_root)} && "
                f"tar -xzf {shlex.quote(remote_archive)} -C {shlex.quote(remote_root)} && "
                f"printf '%s\\n' {shlex.quote(revision)} > {shlex.quote(posixpath.join(remote_root, '.eptools-deployed'))} && "
                f"printf '%s\\n' {shlex.quote(revision)} > {shlex.quote(posixpath.join(posixpath.dirname(remote_root), 'CURRENT'))} && "
                f"chmod -R go-w,a+rX {shlex.quote(remote_root)} && "
                f"chmod 644 {shlex.quote(posixpath.join(posixpath.dirname(remote_root), 'CURRENT'))} && "
                f"rm -f {shlex.quote(remote_archive)}"
            )
            transport.run(command)

    def _launch(self, transport: SSHTransport, pipeline: str, remote_dir: str, resume: bool) -> None:
        runner = posixpath.join(self.remote_install_roots[pipeline], "bin", "runner.py")
        mode = "resume" if resume else "run"
        launch_log = posixpath.join(remote_dir, "runner-launch.log")
        command = (
            f"nohup python3 {shlex.quote(runner)} {mode} --job-dir {shlex.quote(remote_dir)} "
            f"> {shlex.quote(launch_log)} 2>&1 < /dev/null &"
        )
        transport.run(command)

    def _user_job_root(self, transport: SSHTransport, pipeline: str) -> str:
        return posixpath.join(self.remote_job_roots[pipeline], _safe_username(transport.username()))


def _catalog_flag(field: str, value: Any) -> Optional[bool]:
    if _is_blank(value):
        return None
    if isinstance(value, str):
        value = value.strip()
    if value in (0, "0"):
        return False
    if value in (1, "1"):
        return True
    raise ValueError(f"{field} must be 0, 1, or blank")


def _catalog_ids(value: Any, field: str) -> Sequence[Any]:
    if _is_blank(value):
        raise ValueError(f"{field} is required")
    if isinstance(value, str) and value.strip().startswith(("[", "(")):
        try:
            value = ast.literal_eval(value.strip())
        except (SyntaxError, ValueError) as exc:
            raise ValueError(f"{field} must contain valid observation or detector IDs") from exc
    return value if isinstance(value, (list, tuple)) else [value]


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


def _validate_remote_roots(name: str, roots: Mapping[str, str]) -> Dict[str, str]:
    validated: Dict[str, str] = {}
    for pipeline in ("wxt", "fxt"):
        value = roots.get(pipeline)
        if not value:
            raise ValueError(f"Missing {name} mapping for {pipeline}")
        value = str(value)
        if not posixpath.isabs(value):
            raise ValueError(f"{name}[{pipeline!r}] must be an absolute POSIX path")
        normalized = posixpath.normpath(value)
        if normalized == "/" or normalized.startswith("/home/"):
            raise ValueError(f"{name}[{pipeline!r}] must be a shared non-home directory")
        validated[pipeline] = normalized
    return validated


def _safe_username(username: str) -> str:
    value = str(username or "").strip()
    if not value or value in {".", ".."} or "/" in value:
        raise ValueError("SSH username cannot be used as a remote job-directory name")
    return value
