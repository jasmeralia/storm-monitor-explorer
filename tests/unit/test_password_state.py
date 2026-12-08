"""Tests for persistent password verifier storage."""

from __future__ import annotations

import json

import pytest

from storm_monitor_explorer.security import password_state


def test_password_state_load_returns_none_when_file_is_missing(tmp_path) -> None:
    assert password_state.load_password_state(tmp_path / "missing.json") is None


def test_password_state_loads_valid_owner_only_file(tmp_path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"password_hash": "synthetic-hash", "session_version": 3}))
    path.chmod(0o600)

    loaded = password_state.load_password_state(path)

    assert loaded == password_state.PasswordState("synthetic-hash", 3)


def test_password_state_rejects_group_access(tmp_path) -> None:
    path = tmp_path / "state.json"
    path.write_text('{"password_hash":"synthetic-hash","session_version":1}')
    path.chmod(0o640)

    with pytest.raises(ValueError, match="group or others"):
        password_state.load_password_state(path)


@pytest.mark.parametrize(
    "contents",
    [
        "not-json",
        "{}",
        '{"password_hash":"","session_version":1}',
        '{"password_hash":"synthetic-hash","session_version":true}',
    ],
)
def test_password_state_rejects_invalid_contents(tmp_path, contents: str) -> None:
    path = tmp_path / "state.json"
    path.write_text(contents)
    path.chmod(0o600)

    with pytest.raises(ValueError, match="valid password state"):
        password_state.load_password_state(path)


def test_password_state_wraps_read_errors(tmp_path) -> None:
    with pytest.raises(ValueError, match="cannot be read"):
        password_state.load_password_state(tmp_path)


def test_password_state_cleans_up_temporary_file_after_replace_failure(
    tmp_path, monkeypatch
) -> None:
    def fail_replace(_source, _destination) -> None:
        raise OSError("synthetic replace failure")

    monkeypatch.setattr(password_state.os, "replace", fail_replace)

    with pytest.raises(OSError, match="synthetic replace failure"):
        password_state.save_password_state(tmp_path / "state.json", "synthetic-hash", 2)

    assert list(tmp_path.iterdir()) == []
