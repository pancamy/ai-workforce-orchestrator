from workforce.config import WorkforceConfig
from workforce.tools import WorkspaceTools


def test_path_escape_and_default_write_denial(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    tools = WorkspaceTools(root, WorkforceConfig())
    result = tools.dispatch("write_file", {"path": "test.txt", "content": "no"})
    assert result.ok is False
    escaped = tools.dispatch("read_file", {"path": "../outside"})
    assert escaped.ok is False


def test_authorized_write_and_symlink_escape(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    tools = WorkspaceTools(root, WorkforceConfig(allow_write=True), writable=True)
    assert tools.dispatch("write_file", {"path": "notes.txt", "content": "ok"}).ok
    assert not tools.dispatch("write_file", {"path": "escape/pwn.txt", "content": "no"}).ok
    assert not (outside / "pwn.txt").exists()


def test_unapproved_command_rejected(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    result = WorkspaceTools(root, WorkforceConfig()).dispatch("shell", {"command": "echo unsafe"})
    assert not result.ok


def test_sensitive_files_remain_protected_with_write_enabled(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    tools = WorkspaceTools(root, WorkforceConfig(allow_write=True), writable=True)
    assert not tools.dispatch("write_file", {"path": ".env", "content": "TOKEN=x"}).ok
    assert not tools.dispatch("write_file", {"path": "models/best.pt", "content": "weights"}).ok


def test_read_permission_can_be_disabled(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "example.txt").write_text("private", encoding="utf-8")
    result = WorkspaceTools(root, WorkforceConfig(allow_read=False)).dispatch(
        "read_file", {"path": "example.txt"})
    assert not result.ok
