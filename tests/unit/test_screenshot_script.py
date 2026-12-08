"""Synthetic mount table generation for fixture screenshots."""

from pathlib import Path

from scripts.make_screenshots import build_mountinfo_text


def test_build_mountinfo_text_marks_each_fixture_mount_read_only(tmp_path: Path) -> None:
    wishlist = tmp_path / "wishlists.sqlite3"
    trakt = tmp_path / "trakt.sqlite3"
    adult_dir = tmp_path / "adult"

    lines = build_mountinfo_text(wishlist, trakt, adult_dir).splitlines()

    assert len(lines) == 3
    fields = [line.split() for line in lines]
    assert [Path(row[4]) for row in fields] == [
        wishlist.resolve(),
        trakt.resolve(),
        adult_dir.resolve(),
    ]
    assert all("ro" in row[5].split(",") for row in fields)
    assert fields[2][3] != "/"
