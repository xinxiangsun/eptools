"""Read deployed defaults and saved job settings over SFTP."""

from __future__ import annotations

import json
import posixpath
from typing import Any, Dict, Optional


def current_revision(transport, root: str) -> str:
    """Read the same version selector used for submissions, without deploying."""
    marker = posixpath.join(root, "CURRENT")
    if not transport.exists(marker):
        raise FileNotFoundError(f"No deployment selected at {marker}")
    revision = transport.get_bytes(marker).decode().strip()
    if revision in {"", ".", ".."} or any(char in revision for char in "/\\\x00\n\r"):
        raise ValueError("Invalid CURRENT revision marker")
    return revision


def read_defaults(transport, root: str, pipeline: str) -> dict:
    base = posixpath.join(root, "pipelines", pipeline)
    revision = current_revision(transport, base)
    snapshot = posixpath.join(base, revision)
    files = ("defaults.json", "config.json")
    return _read(transport, snapshot, files, f"{pipeline.upper()} deployment {revision}")


def read_job(transport, root: str, pipeline: str, job_id: str) -> dict:
    request = posixpath.join(root, "request.json")
    if not transport.exists(request):
        raise FileNotFoundError(f"Remote job does not exist: {job_id}")
    job = transport.get_json(request)
    if job.get("job_id") != job_id or job.get("pipeline") != pipeline:
        raise ValueError(f"Job metadata does not match {pipeline} job {job_id}")
    # Older runners saved their full settings in work/. A beta request alone
    # only contains overrides, and CURRENT may have changed since submission.
    files = ("artifacts/provenance/config.json", f"work/{pipeline}.config.json")
    return _read(transport, root, files, f"{pipeline.upper()} job {job_id}")


def _read(transport, root, files, label):
    for filename in files:
        path = posixpath.join(root, filename)
        if transport.exists(path):
            values = transport.get_json(path)
            if not isinstance(values, dict) or not values:
                raise ValueError(f"Invalid configuration for {label}")
            return _public(values)
    raise FileNotFoundError(f"No saved configuration available for {label}")


def _public(value):
    """Normalize legacy FXT keys and mask credentials before any lookup or output."""
    if isinstance(value, list):
        return [_public(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for name, item in value.items():
        key = _key(name)
        if key in {"ep_username", "ep_password", "username", "password"} and item is not None:
            result[key] = "<redacted>"
        else:
            result[key] = _public(item)
    return result


def _key(name):
    name = name.lower()
    return "download" if name == "download_level1" else name


def select(values: Dict[str, Any], key: Optional[str]) -> Any:
    """Select a typed value or section using its dotted path."""
    if key is None:
        return values
    for part in key.split("."):
        name = _key(part)
        if not isinstance(values, dict) or name not in values:
            raise KeyError(f"Unknown setting: {key}")
        values = values[name]
    return values


def describe(value, key=None, *, names_only=False):
    """Match the local pipeline's dotted display without importing a science package."""
    if key is not None and not names_only:
        return json.dumps(value, indent=2, ensure_ascii=False)
    entries = _entries(value, key or "")
    if names_only:
        return "\n".join(name for name, _ in entries)
    return "\n".join(f"{name} = {json.dumps(item, ensure_ascii=False)}" for name, item in entries)


def _entries(value, key):
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _entries(item, f"{key}.{name}" if key else name)
    else:
        yield key, value
