"""Persistent password state for the optional account settings page."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PasswordState:
    """Password verifier and session generation persisted outside the container image."""

    password_hash: str
    session_version: int


def load_password_state(path: Path) -> PasswordState | None:
    """Load an optional mode-0600 state file; a missing file uses environment settings."""
    try:
        metadata = path.stat()
        contents = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("AUTH_PASSWORD_STATE_PATH cannot be read") from exc

    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise ValueError("AUTH_PASSWORD_STATE_PATH must not be accessible by group or others")
    try:
        payload = json.loads(contents)
        password_hash = payload["password_hash"]
        session_version = payload["session_version"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ValueError("AUTH_PASSWORD_STATE_PATH must contain valid password state") from exc
    if (
        not isinstance(password_hash, str)
        or not password_hash
        or not isinstance(session_version, int)
        or isinstance(session_version, bool)
        or session_version < 1
    ):
        raise ValueError("AUTH_PASSWORD_STATE_PATH must contain valid password state")
    return PasswordState(password_hash, session_version)


def save_password_state(path: Path, password_hash: str, session_version: int) -> None:
    """Atomically persist a password verifier using owner-only file permissions."""
    payload = json.dumps(
        {"password_hash": password_hash, "session_version": session_version},
        separators=(",", ":"),
    )
    descriptor, temporary_name = tempfile.mkstemp(prefix=".password-state-", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise
