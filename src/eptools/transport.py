"""Paramiko-backed SSH/SFTP operations.

Paramiko is imported lazily so request validation and unit tests do not need a
live SSH dependency.
"""

from __future__ import annotations

import io
import json
import os
import posixpath
import stat
import getpass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .models import HostProfile


class RemoteCommandError(RuntimeError):
    def __init__(self, command: str, code: int, stdout: str, stderr: str):
        super().__init__(f"Remote command failed with exit code {code}: {command}\n{stderr}")
        self.command = command
        self.code = code
        self.stdout = stdout
        self.stderr = stderr


class SSHTransport:
    def __init__(
        self,
        profile: HostProfile,
        password: Optional[str] = None,
        ssh_config: str = "~/.ssh/config",
    ) -> None:
        self.profile = profile
        self.password = password
        self.ssh_config = str(Path(ssh_config).expanduser())
        self._client = None
        self._sftp = None

    def _connection_fields(self) -> Dict[str, Any]:
        fields: Dict[str, Any] = {}
        try:
            import paramiko

            parser = paramiko.SSHConfig()
            config_path = Path(self.ssh_config)
            if config_path.exists():
                with config_path.open("r", encoding="utf-8") as handle:
                    parser.parse(handle)
                fields.update(parser.lookup(self.profile.alias))
        except ImportError as exc:
            raise RuntimeError(
                "Paramiko is required for remote jobs. Install eptools with "
                "`python -m pip install -e .`."
            ) from exc

        fields["hostname"] = self.profile.hostname or fields.get("hostname") or self.profile.alias
        fields["username"] = self.profile.username or fields.get("user")
        fields["port"] = self.profile.port or int(fields.get("port", 22))
        identity = self.profile.key_filename or fields.get("identityfile")
        if isinstance(identity, (list, tuple)):
            identity = identity[0] if identity else None
        fields["key_filename"] = str(Path(identity).expanduser()) if identity else None
        return fields

    def connect(self) -> "SSHTransport":
        if self._client is not None:
            return self
        import paramiko

        fields = self._connection_fields()
        client = paramiko.SSHClient()
        client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(
            hostname=fields["hostname"],
            port=fields["port"],
            username=fields["username"],
            key_filename=fields["key_filename"],
            password=self.password,
            look_for_keys=True,
            allow_agent=True,
            timeout=30,
        )
        self._client = client
        self._sftp = client.open_sftp()
        return self

    @property
    def sftp(self):
        self.connect()
        return self._sftp

    def close(self) -> None:
        if self._sftp is not None:
            self._sftp.close()
        if self._client is not None:
            self._client.close()
        self._sftp = None
        self._client = None

    def __enter__(self) -> "SSHTransport":
        return self.connect()

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def home(self) -> str:
        return self.sftp.normalize(".")

    def username(self) -> str:
        self.connect()
        active = self._client.get_transport()
        if active is not None and active.get_username():
            return active.get_username()
        return self._connection_fields().get("username") or getpass.getuser()

    def run(self, command: str, check: bool = True) -> Tuple[int, str, str]:
        """Run a command on the remote server; callers pre-quote interpolated
        values with shlex.quote before the string reaches this method."""
        self.connect()
        _stdin, stdout, stderr = self._client.exec_command(command)
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        code = stdout.channel.recv_exit_status()
        if check and code != 0:
            raise RemoteCommandError(command, code, out, err)
        return code, out, err

    def mkdir(self, remote_path: str, mode: Optional[int] = None) -> None:
        current = "/" if remote_path.startswith("/") else ""
        for part in remote_path.strip("/").split("/"):
            if not part:
                continue
            current = posixpath.join(current, part)
            try:
                self.sftp.stat(current)
            except OSError:
                self.sftp.mkdir(current)
        if mode is not None:
            self.sftp.chmod(remote_path, mode)

    def exists(self, remote_path: str) -> bool:
        try:
            self.sftp.stat(remote_path)
            return True
        except OSError:
            return False

    def put_file(self, local_path: Path, remote_path: str, mode: Optional[int] = None) -> None:
        self.mkdir(posixpath.dirname(remote_path))
        self.sftp.put(str(local_path), remote_path)
        if mode is not None:
            self.sftp.chmod(remote_path, mode)

    def put_bytes(self, data: bytes, remote_path: str, mode: Optional[int] = None) -> None:
        self.mkdir(posixpath.dirname(remote_path))
        with self.sftp.file(remote_path, "wb") as handle:
            handle.write(data)
        if mode is not None:
            self.sftp.chmod(remote_path, mode)

    def put_json(self, data: Dict[str, Any], remote_path: str, mode: int = 0o600) -> None:
        payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        self.put_bytes(payload, remote_path, mode=mode)

    def get_bytes(self, remote_path: str) -> bytes:
        with self.sftp.file(remote_path, "rb") as handle:
            return handle.read()

    def get_json(self, remote_path: str) -> Dict[str, Any]:
        return json.loads(self.get_bytes(remote_path).decode("utf-8"))

    def get_file(self, remote_path: str, local_path: Path) -> None:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        self.sftp.get(remote_path, str(local_path))
