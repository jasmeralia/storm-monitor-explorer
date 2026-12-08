"""Parse Linux mountinfo and check database mount shape and journal mode."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


def _unescape(value: str) -> str:
    return (
        value.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def parse_mountpoints(mountinfo: str) -> set[Path]:
    """Extract and decode mount points from `/proc/self/mountinfo` text."""
    points: set[Path] = set()
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) >= 5:
            points.add(Path(_unescape(fields[4])))
    return points


def mount_options_for(path: str | Path, mountinfo: str) -> frozenset[str] | None:
    """Return options from the deepest mount containing a path."""
    entry = mount_entry_for(path, mountinfo)
    return entry[1] if entry else None


def mount_entry_for(path: str | Path, mountinfo: str) -> tuple[Path, frozenset[str], str] | None:
    """Return the deepest mount point and its options for a path."""
    target = Path(path).resolve()
    candidates: list[tuple[int, Path, frozenset[str], str]] = []
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) >= 6:
            mountpoint = Path(_unescape(fields[4])).resolve()
            if target == mountpoint or mountpoint in target.parents:
                candidates.append(
                    (
                        len(mountpoint.parts),
                        mountpoint,
                        frozenset(fields[5].split(",")),
                        _unescape(fields[3]),
                    )
                )
    if not candidates:
        return None
    _, point, options, root = max(candidates, key=lambda entry: entry[0])
    return point, options, root


def classify_mount(path: str | Path, mountinfo: str) -> str:
    """Classify an exact file mount, a containing directory mount, or other path."""
    database_path = Path(path).resolve()
    mountpoints = {point.resolve() for point in parse_mountpoints(mountinfo)}
    if database_path in mountpoints:
        return "file"
    if any(parent in mountpoints for parent in database_path.parents):
        return "directory"
    return "other"


def is_writable_directory_mount(path: str | Path, mountinfo: str) -> bool:
    """Identify a writable bind mount containing a WAL database."""
    entry = mount_entry_for(path, mountinfo)
    return bool(entry and entry[2] != "/" and "rw" in entry[1] and "ro" not in entry[1])


@dataclass(frozen=True)
class MountCheck:
    """Mount compatibility and the operator-facing warning, if any."""

    status: str
    shape: str
    reason: str = ""
    warning: str = ""


def validate_mount_shape(path: str | Path, wal_database: bool, mountinfo: str) -> MountCheck:
    """Validate read-only WAL directory mounts and warn for rollback file mounts."""
    shape = classify_mount(path, mountinfo)
    if wal_database and shape == "file":
        return MountCheck(
            "incompatible",
            shape,
            "WAL database must be mounted as a directory",
        )
    if wal_database and shape == "directory" and is_writable_directory_mount(path, mountinfo):
        return MountCheck("incompatible", shape, "WAL database directory mount must be read-only")
    if not wal_database and shape == "file":
        return MountCheck(
            "ok", shape, warning="single-file mount: hot-journal detection unavailable"
        )
    return MountCheck("ok", shape)


HOT_JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")


def has_hot_rollback_journal(path: str | Path) -> bool:
    """Check for a valid rollback-journal header without opening or changing it."""
    database_path = Path(path)
    journal_path = Path(f"{database_path}-journal")
    try:
        with journal_path.open("rb") as journal:
            header = journal.read(28)
        return (
            len(header) == 28
            and header.startswith(HOT_JOURNAL_MAGIC)
            and wal_header(database_path) is False
        )
    except OSError:
        return False


def wal_header(path: str | Path) -> bool | None:
    """Read the SQLite header journal-mode bytes (2 means WAL, 1 rollback)."""
    try:
        with Path(path).open("rb") as database:
            header = database.read(20)
    except OSError:
        return None
    if len(header) < 20 or header[:16] != b"SQLite format 3\x00":
        return None
    return header[18:20] == b"\x02\x02"


def shared_directory_file_count(path: str | Path) -> int:
    """Count unrelated sibling files without disclosing their names."""
    database_path = Path(path)
    allowed = {
        database_path.name,
        f"{database_path.name}-wal",
        f"{database_path.name}-shm",
        f"{database_path.name}-journal",
    }
    try:
        return sum(1 for entry in database_path.parent.iterdir() if entry.name not in allowed)
    except OSError:
        return 0
