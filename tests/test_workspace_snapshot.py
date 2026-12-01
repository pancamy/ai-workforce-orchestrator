import os
import stat

import pytest

from workforce.repository.workspace_snapshot import SnapshotLimits, snapshot_workspace


def _private_root(path):
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def test_snapshot_copies_binary_files_and_excludes_git_and_sensitive_names(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "nested").mkdir()
    binary = b"\x00\xff\x80binary\n\x00"
    (source / "nested" / "payload.bin").write_bytes(binary)
    (source / ".git").mkdir()
    (source / ".git" / "config").write_text("git metadata")
    (source / "nested" / ".GiT").mkdir()
    (source / "nested" / ".GiT" / "objects").write_text("nested git metadata")
    (source / ".env.local").write_text("token")
    (source / "nested" / "private-signing.pem").write_text("key")
    (source / "nested" / "ordinary.txt").write_text("copied")
    destination = snapshot_workspace(source, _private_root(tmp_path / "private"))

    assert (destination / "nested" / "payload.bin").read_bytes() == binary
    assert (destination / "nested" / "ordinary.txt").read_text() == "copied"
    assert not (destination / ".git").exists()
    assert not (destination / "nested" / ".GiT").exists()
    assert not (destination / ".env.local").exists()
    assert not (destination / "nested" / "private-signing.pem").exists()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    assert stat.S_IMODE((destination / "nested" / "ordinary.txt").stat().st_mode) == 0o600


def test_snapshot_skips_local_environment_directories_before_inspecting_symlinks(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "app.py").write_text("print('safe source')\n")
    outside = tmp_path / "outside-python"
    outside.write_text("not copied")
    environment_bin = source / ".venv" / "bin"
    environment_bin.mkdir(parents=True)
    (environment_bin / "python").symlink_to(outside)
    (source / "node_modules").mkdir()
    (source / "node_modules" / "tool").symlink_to(outside)

    destination = snapshot_workspace(source, _private_root(tmp_path / "private"))

    assert (destination / "app.py").exists()
    assert not (destination / ".venv").exists()
    assert not (destination / "node_modules").exists()
    assert outside.read_text() == "not copied"


@pytest.mark.parametrize("entry_type", ["symlink", "hardlink", "fifo"])
def test_snapshot_rejects_symlinks_hardlinks_and_special_files(tmp_path, entry_type):
    source = tmp_path / "repo"
    source.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")

    if entry_type == "symlink":
        (source / "entry").symlink_to(outside)
    elif entry_type == "hardlink":
        (source / "entry").hardlink_to(outside)
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFO creation is unavailable")
        os.mkfifo(source / "entry")

    private_root = _private_root(tmp_path / "private")
    with pytest.raises(PermissionError):
        snapshot_workspace(source, private_root)
    assert not (private_root / "source").exists()
    assert outside.read_bytes() == b"outside"


@pytest.mark.parametrize(
    ("limits", "message"),
    [
        (SnapshotLimits(max_file_bytes=3, max_total_bytes=20, max_files=10), "per-file"),
        (SnapshotLimits(max_file_bytes=20, max_total_bytes=5, max_files=10), "cumulative"),
        (SnapshotLimits(max_file_bytes=20, max_total_bytes=20, max_files=1), "file count"),
    ],
)
def test_snapshot_enforces_each_copy_limit_and_removes_partial_output(tmp_path, limits, message):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "a.bin").write_bytes(b"1234")
    (source / "b.bin").write_bytes(b"5678")
    private_root = _private_root(tmp_path / "private")

    with pytest.raises(ValueError, match=message):
        snapshot_workspace(source, private_root, limits=limits)
    assert not (private_root / "source").exists()


def test_snapshot_refuses_existing_destination_and_non_private_workspace_root(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    private_root = _private_root(tmp_path / "private")
    existing = private_root / "source"
    existing.mkdir()
    marker = existing / "keep"
    marker.write_text("untouched")

    with pytest.raises(FileExistsError):
        snapshot_workspace(source, private_root)
    assert marker.read_text() == "untouched"

    shared_root = tmp_path / "shared"
    shared_root.mkdir(mode=0o755)
    shared_root.chmod(0o755)
    with pytest.raises(PermissionError, match="Private workspace"):
        snapshot_workspace(source, shared_root)


def test_snapshot_detects_root_swap_without_following_replacement(tmp_path, monkeypatch):
    import workforce.repository.workspace_snapshot as snapshot_module

    source = tmp_path / "repo"
    source.mkdir()
    (source / "inside.txt").write_text("authorized")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not authorized")
    private_root = _private_root(tmp_path / "private")
    real_listdir = os.listdir
    list_calls = 0

    def swap_root_on_source_listing(fd):
        nonlocal list_calls
        list_calls += 1
        # The first descriptor listing verifies the new destination is empty.
        if list_calls == 2:
            moved = tmp_path / "repo-moved"
            source.rename(moved)
            source.symlink_to(outside, target_is_directory=True)
        return real_listdir(fd)

    monkeypatch.setattr(snapshot_module.os, "listdir", swap_root_on_source_listing)
    with pytest.raises(PermissionError, match="root changed"):
        snapshot_workspace(source, private_root)

    assert (outside / "secret.txt").read_text() == "not authorized"
    assert not (private_root / "source").exists()
