"""High-level eptools client."""

from __future__ import annotations

import ast
import hashlib
from importlib import import_module
import json
import os
import posixpath
import shlex
import subprocess
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional, Sequence, Union

from .config import current_revision, read_defaults, read_job, select
from .job import PipelineJob
from .models import (
    FXTSource, HostProfile, WXTObservation, WXTSource, _is_blank, normalize_local_root,
)
from .transport import SSHTransport

if TYPE_CHECKING:
    from fxt_pipeline import FXTConfig, FXTSource as NativeFXTSource
    from wxt_pipeline import WXTConfig, WXTSource as NativeWXTSource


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
        fxt_image: str = "ep-fxt-pipeline:v2.0-eptatools-0.5.0",
        remote_install_roots: Optional[Mapping[str, str]] = None,
        remote_job_roots: Optional[Mapping[str, str]] = None,
        wxt_python: Optional[str] = None,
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
        self.wxt_python = wxt_python

    def _transport(self, host_alias: str) -> SSHTransport:
        profile = next(item for item in self.hosts.values() if item.alias == host_alias)
        password = self.ssh_password if profile.password is None else profile.password
        return SSHTransport(profile, password=password)

    def submit_wxt(
        self,
        source: Union[WXTSource, NativeWXTSource],
        *,
        review_regions: bool = False,
        clobber: bool = False,
        config: Optional[WXTConfig] = None,
        config_overrides: Optional[Mapping[str, Any]] = None,
        options: Optional[Mapping[str, Any]] = None,
    ) -> PipelineJob:
        """Submit WXT with a WXTConfig or nested beta configuration values."""
        source = _client_source(source)
        if not isinstance(source, WXTSource):
            raise TypeError("submit_wxt requires a WXTSource")
        return self._submit(
            "wxt",
            source.to_dict(),
            {"review_regions": review_regions, "clobber": clobber,
             **_submission_options("wxt", options, config, config_overrides)},
        )

    def submit_fxt(
        self,
        source: Union[FXTSource, NativeFXTSource],
        *,
        review_pileup: str = "if_bright",
        config: Optional[FXTConfig] = None,
        config_overrides: Optional[Mapping[str, Any]] = None,
        options: Optional[Mapping[str, Any]] = None,
    ) -> PipelineJob:
        """Submit FXT with an FXTConfig or nested beta configuration values."""
        source = _client_source(source)
        if not isinstance(source, FXTSource):
            raise TypeError("submit_fxt requires an FXTSource")
        if source.nh_galactic is None:
            raise ValueError("FXT spectral fitting requires nH_Galactic (10^22 cm^-2)")
        if review_pileup not in {"if_bright", "always", "never"}:
            raise ValueError("review_pileup must be if_bright, always, or never")
        if not self.ep_username or not self.ep_password:
            raise ValueError("EP data-center username and password are required for FXT download")
        return self._submit(
            "fxt",
            source.to_dict(),
            {"review_pileup": review_pileup, "fxt_image": self.fxt_image,
             **_submission_options("fxt", options, config, config_overrides)},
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
                if values.get("auto_obs") and obs_ids:
                    roles = [
                        "pre_pointed" if obs_id == obs_ids[0] else "post_pointed"
                        for obs_id in obs_ids
                    ]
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
        pipeline: Union[str, WXTSource, FXTSource, NativeWXTSource, NativeFXTSource],
        source: Optional[Union[WXTSource, FXTSource, NativeWXTSource, NativeFXTSource]] = None,
        **kwargs,
    ) -> PipelineJob:
        """Submit prepared parameters, forwarding options and configuration to the pipeline."""
        if source is None and not isinstance(pipeline, str):
            source = _client_source(pipeline)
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

    def config(self, pipeline: str, key: Optional[str] = None, *, job_id: Optional[str] = None) -> Any:
        """Read deployed defaults or a job's saved settings, optionally at a dotted key.

        The return value is a dictionary, list or scalar. This read-only query
        requires SSH access but no local EFXT installation or runner update.
        """
        if pipeline not in self.hosts:
            raise ValueError("pipeline must be 'wxt' or 'fxt'")
        if job_id is not None:
            job_id = _job_id(job_id)
        with self._transport(self.hosts[pipeline].alias) as transport:
            if job_id is None:
                values = read_defaults(transport, self.remote_install_roots[pipeline], pipeline)
            else:
                root = posixpath.join(self._user_job_root(transport, pipeline), job_id)
                values = read_job(transport, root, pipeline, job_id)
        return select(values, key)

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
        job_id = _job_id(job_id)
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
                    "runner": context["runner"],
                    "runner_sha256": context["runner_sha256"],
                    "pipeline_root": context["pipeline_root"],
                    "pipeline_revision": context["revision"],
                    "wxt_init_script": context.get("wxt_init_script"),
                },
            }
            if pipeline == "wxt":
                runtime = posixpath.join(context["install_root"], "envs", "wxt-" + context["revision"], "bin", "python")
                request["deployment"]["wxt_python"] = self.wxt_python or (runtime if transport.exists(runtime) else "python3")
            else:
                image = options["fxt_image"]
                if not image.endswith(":v1.30"):
                    _, image_id, _ = transport.run("docker image inspect --format '{{.Id}}' -- " + shlex.quote(image))
                    if not image_id.strip().startswith("sha256:"):
                        raise RuntimeError("Cannot resolve the FXT container image")
                    request["deployment"]["image_id"] = image_id.strip()
            transport.put_json(request, posixpath.join(remote_dir, "request.json"))
            secrets = posixpath.join(remote_dir, "private", "secrets.json")
            try:
                if pipeline == "fxt":
                    transport.mkdir(posixpath.dirname(secrets), mode=0o700)
                    transport.put_json(
                        {"ep_username": self.ep_username, "ep_password": self.ep_password}, secrets,
                    )
                self._launch(transport, pipeline, remote_dir, resume=False)
            except Exception as exc:
                if pipeline == "fxt":
                    try:
                        transport.run("rm -f -- " + shlex.quote(secrets))
                    except Exception as cleanup:
                        raise RuntimeError(f"Check the private login file for FXT job {job_id}") from cleanup
                raise RuntimeError(f"Could not confirm launch of {pipeline.upper()} job {job_id}") from exc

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
        base = posixpath.join(install_root, "pipelines", pipeline)
        if can_deploy:
            revision = _revision(local_root)
            self._upload_pipeline(transport, local_root, posixpath.join(base, revision), revision)
        revision = current_revision(transport, base)
        snapshot = posixpath.join(base, revision)
        marker = posixpath.join(snapshot, ".eptools-deployed")
        if not transport.exists(marker) or transport.get_bytes(marker).decode().strip() != revision:
            raise RuntimeError(f"Incomplete {pipeline.upper()} deployment {revision}")

        # Only the maintainer changes the active entrypoints. Requests and
        # resumptions refer to immutable scripts instead of a moving symlink.
        scripts, bundle = _launcher_files(pipeline)
        directory = posixpath.join(install_root, "bin", bundle)
        for name, (_, digest) in scripts.items():
            remote = posixpath.join(directory, name)
            active = posixpath.join(install_root, "bin", name + ".sha256")
            if (not transport.exists(active) or transport.get_bytes(active).decode().strip() != digest
                    or not transport.exists(remote)
                    or hashlib.sha256(transport.get_bytes(remote)).hexdigest() != digest):
                raise RuntimeError(
                    f"Shared {name} does not match this eptatools client. "
                    "Check the deployed version and upgrade the client before submitting."
                )
        if current_revision(transport, base) != revision:
            raise RuntimeError("Deployment changed during preflight. Retry the submission.")
        return {
            "install_root": install_root,
            "user_job_root": user_job_root,
            "runner": posixpath.join(directory, "runner.py"),
            "runner_sha256": scripts["runner.py"][1],
            "pipeline_root": snapshot,
            "revision": revision,
            "wxt_init_script": posixpath.join(directory, "wxt-init.sh") if pipeline == "wxt" else "",
        }

    def _upload_pipeline(self, transport: SSHTransport, root: Path, remote_root: str, revision: str) -> None:
        with tempfile.TemporaryDirectory(prefix="eptools-deploy-") as tmp:
            archive = Path(tmp) / "pipeline.tar.gz"
            pipeline = posixpath.basename(posixpath.dirname(remote_root))
            package = f"{pipeline}_pipeline"
            defaults = Path(tmp) / "defaults.json"
            if (root / package / "remote.py").is_file():
                # Export settings from the checkout selected for this deployment.
                output = subprocess.check_output(
                    [sys.executable, "-B", "-E", "-m", package, "config", "--json"], cwd=root
                )
                values = json.loads(output)
                if not isinstance(values, dict) or not values:
                    raise ValueError(f"Invalid default configuration for {pipeline}")
                defaults.write_bytes(output)
            scripts, bundle = _launcher_files(pipeline)
            with tarfile.open(archive, "w:gz") as tar:
                # Beta jobs only need the instrument package and its resources.
                tree = root / package if defaults.exists() else root
                for path in sorted(tree.rglob("*")):
                    relative = path.relative_to(root)
                    if _excluded(relative) or relative == Path("defaults.json"):
                        continue
                    if path.is_symlink():
                        raise ValueError(f"Cannot deploy symlink {relative}")
                    tar.add(path, arcname=str(relative), recursive=False)
                if defaults.exists():
                    tar.add(defaults, arcname=defaults.name)
                for name, (path, digest) in scripts.items():
                    checksum = Path(tmp) / (name + ".sha256")
                    checksum.write_text(digest + "\n")
                    tar.add(path, arcname=".launcher/" + name)
                    tar.add(checksum, arcname=".launcher/" + checksum.name)
            remote_archive = remote_root + "." + uuid.uuid4().hex + ".tar.gz"
            transport.put_file(archive, remote_archive, mode=0o600)
            transport.run(_activate_snapshot(remote_archive, remote_root, revision, bundle, _sha256_file(archive)))

    def _launch(self, transport: SSHTransport, pipeline: str, remote_dir: str, resume: bool) -> None:
        request = transport.get_json(posixpath.join(remote_dir, "request.json"))
        deployment = request["deployment"]
        runner = deployment.get("runner") or posixpath.join(self.remote_install_roots[pipeline], "bin", "runner.py")
        if deployment.get("runner_sha256"):
            actual = hashlib.sha256(transport.get_bytes(runner)).hexdigest()
            if actual != deployment["runner_sha256"]:
                raise RuntimeError("Saved runner checksum mismatch")
        mode = "resume" if resume else "run"
        launch_log = posixpath.join(remote_dir, "runner-launch.log")
        command = (
            f"umask 077; nohup python3 -B {shlex.quote(runner)} {mode} --job-dir {shlex.quote(remote_dir)} "
            f">> {shlex.quote(launch_log)} 2>&1 < /dev/null &"
        )
        transport.run(command)

    def _user_job_root(self, transport: SSHTransport, pipeline: str) -> str:
        return posixpath.join(self.remote_job_roots[pipeline], _safe_username(transport.username()))


def _launcher_files(pipeline: str):
    """Identify a read-only bundle by the exact bytes of all its launch scripts."""
    paths = {"runner.py": Path(__file__).with_name("_server_runner.py")}
    if pipeline == "wxt":
        paths["wxt-init.sh"] = Path(__file__).with_name("_wxt_init.sh")
    scripts = {name: (path, _sha256_file(path)) for name, path in paths.items()}
    bundle = hashlib.sha256("".join(digest for _, digest in scripts.values()).encode()).hexdigest()
    return scripts, bundle[:24]


def _activate_snapshot(archive, destination, revision, bundle, digest):
    """Stage on the same filesystem and activate verified files under a deployment lock."""
    base = posixpath.dirname(destination)
    bindir = posixpath.join(posixpath.dirname(posixpath.dirname(base)), "bin")
    args = [archive, destination, revision, bundle, digest, base, bindir]
    script = r"""
set -eu
umask 077
archive=$1 dest=$2 revision=$3 bundle=$4 digest=$5 base=$6 bin=$7
exec 9>"$bin/.deploy.lock"
flock -x 9
test "$(sha256sum < "$archive" | cut -d' ' -f1)" = "$digest"
stage=$(mktemp -d "$base/.staging.XXXXXXXX")
mkdir "$stage/source"
tar -xzf "$archive" -C "$stage/source"
mv "$stage/source/.launcher" "$stage/scripts"
printf '%s\n' "$revision" > "$stage/source/.eptools-deployed"
for pair in "scripts:$bin/$bundle" "source:$dest"; do
    from="$stage/${pair%%:*}"
    to=${pair#*:}
    if test -e "$to"; then
        diff -qr "$from" "$to"
    else
        chmod -R a+rX,a-w "$from"
        chmod u+w "$from"
        mv -T "$from" "$to"
        chmod a-w "$to"
    fi
done
printf '%s\n' "$revision" > "$stage/CURRENT"
chmod 444 "$stage/CURRENT"
mkdir "$stage/previous"
if test -f "$base/CURRENT"; then
    cp -p "$base/CURRENT" "$stage/previous/CURRENT"
fi
for script in "$bin/$bundle"/*; do
    name=$(basename "$script")
    if test -e "$bin/$name"; then
        cp -pP "$bin/$name" "$stage/previous/$name"
    fi
    ln -s "$bundle/$name" "$stage/$name"
done
restore() {
    if test -e "$stage/previous/CURRENT"; then
        mv -Tf "$stage/previous/CURRENT" "$base/CURRENT"
    else
        rm -f -- "$base/CURRENT"
    fi
    for script in "$bin/$bundle"/*; do
        name=$(basename "$script")
        if test -e "$stage/previous/$name" || test -L "$stage/previous/$name"; then
            mv -Tf "$stage/previous/$name" "$bin/$name"
        else
            rm -f -- "$bin/$name"
        fi
    done
}
# Keep the v0.4 preflight closed until both the snapshot and launcher are ready.
trap restore EXIT
printf 'deploying\n' > "$stage/busy"
mv -Tf "$stage/busy" "$bin/runner.py.sha256"
for script in "$bin/$bundle"/*; do
    name=$(basename "$script")
    if test "$name" != runner.py.sha256; then
        mv -Tf "$stage/$name" "$bin/$name"
    fi
done
mv -Tf "$stage/CURRENT" "$base/CURRENT"
mv -Tf "$stage/runner.py.sha256" "$bin/runner.py.sha256"
trap - EXIT
chmod -R u+w "$stage"
rm -rf -- "$stage"
rm -f -- "$archive"
"""
    return "sh -c " + shlex.quote(script) + " sh " + " ".join(map(shlex.quote, args))


def _job_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("job_id must be a UUID") from exc


def _client_source(source):
    """Preserve the job's public source format for both native and client inputs."""
    if isinstance(source, (WXTSource, FXTSource)):
        return source
    # Only a caller supplying a native object needs the corresponding package.
    for instrument in ("wxt", "fxt"):
        module = sys.modules.get(f"{instrument}_pipeline")
        native = getattr(module, instrument.upper() + "Source", None)
        if native is None or not isinstance(source, native):
            continue
        fields = dict(
            name=source.name, ra=source.ra_deg, dec=source.dec_deg,
            t0=source.trigger_time, nh_galactic=source.nh_galactic_1e22,
            redshift=source.redshift,
        )
        if instrument == "wxt":
            obs_ids, cmos_ids = zip(*source.observations)
            fields.update(obs_id=obs_ids, cmos_id=cmos_ids, auto_obs=source.auto_obs,
                          is_grb=source.grb, gbm_cover=source.gbm_cover)
        return EPPipelineClient.parameters(instrument, **fields)
    raise TypeError("Submit one eptools or EFXT WXTSource or FXTSource")


def _pipeline_config_type(pipeline):
    return getattr(import_module(f"{pipeline}_pipeline"), f"{pipeline.upper()}Config")


def _submission_options(pipeline, options, config, config_overrides):
    options = dict(options or {})
    if config is not None:
        if config_overrides is not None or "config_overrides" in options:
            raise ValueError("Use either config or config_overrides")
        module_name = f"{pipeline}_pipeline"
        config_name = f"{pipeline.upper()}Config"
        try:
            expected = _pipeline_config_type(pipeline)
        except ModuleNotFoundError as exc:
            if exc.name != module_name:
                raise
            raise TypeError(f"config must be a {config_name} from {module_name}") from exc
        if not isinstance(config, expected):
            raise TypeError(f"config must be a {config_name}")
        overrides = config.to_overrides()
        if overrides:
            config_overrides = overrides

    if config_overrides is not None:
        if "config_overrides" in options:
            raise ValueError("Pass config_overrides only once")
        options["config_overrides"] = config_overrides
    if "config_overrides" not in options:
        return options

    config = options["config_overrides"]
    if not isinstance(config, Mapping):
        raise TypeError("config_overrides must be a mapping")
    config = dict(config)
    download = config.get("download", {})
    if isinstance(download, Mapping) and {"ep_username", "ep_password"} & download.keys():
        raise ValueError("Pass EP credentials to EPPipelineClient, outside config_overrides")
    try:
        options["config_overrides"] = json.loads(json.dumps(config, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("config_overrides must contain JSON-compatible values") from exc
    return options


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
        commit = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        changes = subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"])
        if changes:
            return f"{commit[:12]}-{_tree_digest(root)[:12]}"
        return commit[:12]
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
