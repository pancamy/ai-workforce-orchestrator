import os
import subprocess

import pytest

import workforce.execution.tools as tools_module
from workforce.core.config import WorkforceConfig
from workforce.execution.sandbox_workspace import SandboxResult, SandboxWorkspace
from workforce.execution.tools import WorkspaceTools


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


def test_maven_project_uses_fixed_host_test_command_when_authorized(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pom.xml").write_text("<project />", encoding="utf-8")

    class DirectExecutor:
        def run_command(self, workspace, argv):
            assert workspace == root.resolve()
            assert argv[:3] == ["mvn", "-B", "-ntp"]
            assert argv[3].startswith("-Dproject.build.directory=")
            assert argv[4] == "test"
            return SandboxResult("run_command", b"BUILD SUCCESS", b"", 0, False, False, False, "host")

    tools = WorkspaceTools(
        root, WorkforceConfig(allow_tests=True), direct_executor=DirectExecutor(),
        external_access_approval=lambda action, _details: action == "host_tests",
    )

    result = tools.dispatch("run_tests", {"path": "."})

    assert result.ok
    assert result.output == "BUILD SUCCESS"
    assert result.metadata["operation"] == "run_command"


def test_host_command_requires_fresh_approval_before_each_execution(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    approvals = []

    class DirectExecutor:
        executions = 0

        def run_command(self, workspace, argv):
            self.executions += 1
            return SandboxResult("run_command", b"ok", b"", 0, False, False, False, "host")

    executor = DirectExecutor()

    def approve(action, details):
        approvals.append((action, details))
        return True

    tools = WorkspaceTools(
        root, WorkforceConfig(allow_tests=True), direct_executor=executor,
        external_access_approval=approve,
    )

    for _ in range(2):
        assert tools.dispatch("run_command", {"argv": ["curl", "https://example.test"]}).ok

    assert executor.executions == 2
    assert approvals == [("host_command", ["curl", "https://example.test"])] * 2


def test_host_command_is_blocked_when_user_declines_access(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()

    class DirectExecutor:
        def run_command(self, workspace, argv):
            raise AssertionError("command must not execute after denial")

    tools = WorkspaceTools(
        root, WorkforceConfig(allow_tests=True), direct_executor=DirectExecutor(),
        external_access_approval=lambda _action, _details: False,
    )

    result = tools.dispatch("run_command", {"argv": ["curl", "https://example.test"]})

    assert not result.ok
    assert "not approved" in result.output


def test_host_tests_require_separate_approval(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pom.xml").write_text("<project />", encoding="utf-8")

    class DirectExecutor:
        def run_command(self, workspace, argv):
            raise AssertionError("test command must not execute after denial")

    tools = WorkspaceTools(
        root, WorkforceConfig(allow_tests=True), direct_executor=DirectExecutor(),
        external_access_approval=lambda _action, _details: False,
    )

    result = tools.dispatch("run_tests", {"path": "."})

    assert not result.ok
    assert "not approved" in result.output


def test_maven_project_uses_offline_sandbox_profile(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pom.xml").write_text("<project />", encoding="utf-8")

    class MavenSandbox:
        image = "sha256:" + "a" * 64

        def run(self, workspace, operation, **arguments):
            assert operation == "project_probe"
            assert arguments == {"profile": "maven", "cwd": "."}
            return SandboxResult(operation, b"BUILD SUCCESS", b"", 0, False, False, False, "container")

    tools = WorkspaceTools(
        root, WorkforceConfig(allow_tests=True, sandbox_image=MavenSandbox.image),
        sandbox=MavenSandbox(),
    )

    result = tools.dispatch("run_tests", {"path": "."})

    assert result.ok
    assert result.output == "BUILD SUCCESS"
    assert result.metadata["operation"] == "project_probe"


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


def test_missing_basename_read_suggests_exact_nested_paths_without_contents(tmp_path):
    root = tmp_path / "repo"
    nested = root / "src" / "trading_engine" / "models"
    nested.mkdir(parents=True)
    (nested / "registry.py").write_text("private-test-marker", encoding="utf-8")
    tools = WorkspaceTools(root, WorkforceConfig())

    result = tools.dispatch("read_file", {"path": "ModelRegistry.py"})

    assert not result.ok
    assert "src/trading_engine/models/registry.py" in result.output
    assert "Retry read_file using one exact path" in result.output
    assert "private-test-marker" not in result.output


def test_sandbox_workspace_atomic_exchange_refreshes_safe_root_identity(tmp_path):
    import os

    from workforce.execution.sandbox_workspace import SandboxResult

    parent = tmp_path / "private"
    parent.mkdir(mode=0o700)
    parent.chmod(0o700)
    root = parent / "source"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    (root / "before.txt").write_text("old", encoding="utf-8")

    class ExchangingSandbox:
        image = "sha256:" + "a" * 64

        def run(self, workspace, operation, **arguments):
            old = parent / "old-source"
            workspace.rename(old)
            workspace.mkdir(mode=0o700)
            (workspace / "after.txt").write_text("new", encoding="utf-8")
            return SandboxResult(operation, b"", b"", 0, False, False, False, "container")

    tools = WorkspaceTools(root, WorkforceConfig(sandbox_image=ExchangingSandbox.image),
                           sandbox=ExchangingSandbox())
    result = tools.sandbox_operation("git_status")
    assert result.ok
    assert tools.dispatch("read_file", {"path": "after.txt"}).output == "new"
    assert os.path.samefile(tools.root, root)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    tools = WorkspaceTools(root, WorkforceConfig(allow_write=True, max_file_bytes=1024))
    return root, tools


@pytest.mark.parametrize("path", ["../outside", "inside/../file", "/etc/passwd"])
@pytest.mark.parametrize("operation", ["read_file", "list_files", "write_file"])
def test_rejects_absolute_and_parent_paths(workspace, path, operation):
    _, tools = workspace
    assert not tools.dispatch(operation, {"path": path, "content": "x"}).ok


@pytest.mark.parametrize("path", [".git/config", ".env.local", "keys/client.pem",
                                  "config/public.txt", "secrets/public.txt", "models/best.pt"])
def test_sensitive_paths_are_hidden_and_inaccessible(workspace, path):
    root, tools = workspace
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("sensitive", encoding="utf-8")
    assert not tools.dispatch("read_file", {"path": path}).ok
    assert not tools.dispatch("write_file", {"path": path, "content": "changed"}).ok
    if "/" in path and not path.startswith(("keys/", "models/")):
        assert not tools.dispatch("list_files", {"path": path.split("/")[0]}).ok
    listed = tools.dispatch("list_files", {"path": str(target.parent.relative_to(root))})
    assert not listed.ok or path not in listed.output.splitlines()
    assert target.read_text(encoding="utf-8") == "sensitive"


def test_symlinks_are_never_followed_or_listed(workspace):
    root, tools = workspace
    (root / "real").mkdir()
    (root / "real" / "file").write_text("hello", encoding="utf-8")
    (root / "link").symlink_to(root / "real", target_is_directory=True)
    (root / "filelink").symlink_to(root / "real" / "file")
    (root / "dangling").symlink_to(root / "missing")
    for path in ("link/file", "filelink", "dangling"):
        assert not tools.dispatch("read_file", {"path": path}).ok
        assert not tools.dispatch("write_file", {"path": path, "content": "x"}).ok
    assert not tools.dispatch("list_files", {"path": "link"}).ok
    listing = tools.dispatch("list_files", {"path": "."})
    assert listing.ok and listing.output.splitlines() == ["real"]
    assert (root / "real" / "file").read_text() == "hello"


def test_regular_files_size_limit_and_nested_creation(workspace):
    root, tools = workspace
    assert tools.dispatch("write_file", {"path": "nested/notes.txt", "content": "a" * 1024}).ok
    assert tools.dispatch("read_file", {"path": "nested/notes.txt"}).output == "a" * 1024
    (root / "nested" / "notes.txt").write_text("b" * 1025)
    assert not tools.dispatch("read_file", {"path": "nested/notes.txt"}).ok
    assert not tools.dispatch("write_file", {"path": "nested/notes.txt", "content": "c" * 1025}).ok
    assert (root / "nested" / "notes.txt").read_text() == "b" * 1025


def test_rejects_fifo_and_hardlinks(workspace, tmp_path):
    root, tools = workspace
    os.mkfifo(root / "pipe")
    outside = tmp_path / "outside"
    outside.write_text("secret")
    os.link(outside, root / "alias")
    for path in ("pipe", "alias"):
        assert not tools.dispatch("read_file", {"path": path}).ok
        assert not tools.dispatch("write_file", {"path": path, "content": "changed"}).ok
    assert outside.read_text() == "secret"


@pytest.mark.parametrize("operation", ["read_file", "list_files", "write_file"])
def test_missing_secure_primitives_fail_closed(workspace, monkeypatch, operation):
    root, tools = workspace
    monkeypatch.setattr(tools_module, "_SECURE_FILESYSTEM_SUPPORTED", False)
    result = tools.dispatch(operation, {"path": "file", "content": "x"})
    assert not result.ok and "not supported" in result.output
    assert not (root / "file").exists()


@pytest.mark.parametrize("operation", ["read_file", "write_file"])
def test_file_swap_to_symlink_before_open_is_rejected(workspace, tmp_path, monkeypatch, operation):
    root, tools = workspace
    victim = root / "victim"
    victim.write_text("original")
    outside = tmp_path / "outside"
    outside.write_text("outside")
    original_open = os.open
    swapped = False

    def racing_open(path, flags, *args, **kwargs):
        nonlocal swapped
        if path == "victim" and kwargs.get("dir_fd") is not None and not swapped:
            swapped = True
            victim.unlink()
            victim.symlink_to(outside)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", racing_open)
    assert not tools.dispatch(operation, {"path": "victim", "content": "changed"}).ok
    assert swapped and victim.is_symlink() and outside.read_text() == "outside"


def test_directory_swap_to_symlink_after_mkdir_is_rejected(workspace, tmp_path, monkeypatch):
    root, tools = workspace
    outside = tmp_path / "outside"
    outside.mkdir()
    original_mkdir = os.mkdir

    def racing_mkdir(path, *args, **kwargs):
        original_mkdir(path, *args, **kwargs)
        if path == "newdir":
            (root / "newdir").rmdir()
            (root / "newdir").symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(os, "mkdir", racing_mkdir)
    assert not tools.dispatch("write_file", {"path": "newdir/file", "content": "x"}).ok
    assert not (outside / "file").exists()


def test_swap_after_file_open_cannot_redirect_write(workspace, tmp_path, monkeypatch):
    root, tools = workspace
    victim = root / "victim"
    victim.write_text("original")
    outside = tmp_path / "outside"
    outside.write_text("outside")
    original_open = os.open
    swapped = False

    def racing_open(path, flags, *args, **kwargs):
        nonlocal swapped
        fd = original_open(path, flags, *args, **kwargs)
        if path == "victim" and kwargs.get("dir_fd") is not None and not swapped:
            swapped = True
            victim.rename(root / "displaced")
            victim.symlink_to(outside)
        return fd

    monkeypatch.setattr(os, "open", racing_open)
    result = tools.dispatch("write_file", {"path": "victim", "content": "changed"})
    assert not result.ok  # The attacker-controlled symlink swap is rejected fail-closed.
    assert swapped and victim.is_symlink() and outside.read_text() == "outside"
    assert (root / "displaced").read_text() == "original"


def test_read_limit_enforced_when_file_grows_after_stat(workspace, monkeypatch):
    root, tools = workspace
    target = root / "growing"
    target.write_bytes(b"a" * 1024)
    original_read = os.read
    grew = False

    def racing_read(fd, size):
        nonlocal grew
        if not grew:
            grew = True
            with target.open("ab") as stream:
                stream.write(b"b")
        return original_read(fd, size)

    monkeypatch.setattr(os, "read", racing_read)
    result = tools.dispatch("read_file", {"path": "growing"})
    assert grew and not result.ok and "read limit" in result.output


def test_workspace_root_replacement_is_rejected(workspace):
    root, tools = workspace
    root.rename(root.with_name("old-repo"))
    root.mkdir()
    (root / "file").write_text("replacement")
    for operation in ("read_file", "list_files", "write_file"):
        assert not tools.dispatch(operation, {"path": "file", "content": "x"}).ok
    assert (root / "file").read_text() == "replacement"


def test_git_and_test_tools_use_sandbox_operations_only(tmp_path, monkeypatch):
    root = tmp_path / "private-task"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    (root / "test_sample.py").write_text("def test_sample():\n    assert True\n", encoding="utf-8")
    image = "sha256:" + "c" * 64
    config = WorkforceConfig(sandbox_image=image, allow_git=True, allow_tests=True)
    sandbox = SandboxWorkspace(image)
    calls = []

    def fake_run_operation(workspace, configured_image, operation, *, timeout=120, **arguments):
        calls.append((workspace, configured_image, operation, arguments))
        outputs = {
            "git_head": b"a" * 40,
            "git_branch_current": b"workforce/123e4567-e89b-42d3-a456-426614174000",
            "git_status": b"## workforce/123e4567-e89b-42d3-a456-426614174000",
            "git_diff": b"diff --git a/file b/file\n",
            "pytest": b"1 passed",
        }
        return SandboxResult(operation, outputs.get(operation, b""), b"", 0, False, False,
                             False, "mock-container")

    monkeypatch.setattr("workforce.execution.sandbox_workspace.run_operation", fake_run_operation)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("host subprocess used"))
    tools = WorkspaceTools(root, config, sandbox=sandbox)

    assert tools.dispatch("run_tests", {}).ok
    assert tools.dispatch("git_status", {}).ok
    assert tools.dispatch("git_diff", {}).ok
    assert tools.dispatch("git_stage", {}).ok
    assert tools.dispatch("git_commit", {"message": "reviewed change"}).ok
    assert [call[2] for call in calls] == [
        "pytest", "git_status", "git_head", "git_diff", "git_stage",
        "git_branch_current", "git_stage", "git_commit",
    ]
    assert all(call[0] == root and call[1] == image for call in calls)
    assert calls[0][3] == {"target": "."}
    assert calls[3][3] == {"base": "a" * 40}


def test_git_commit_refuses_non_workforce_branch(tmp_path, monkeypatch):
    root = tmp_path / "task"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    image = "sha256:" + "d" * 64
    config = WorkforceConfig(sandbox_image=image, allow_git=True)
    sandbox = SandboxWorkspace(image)
    calls = []

    def fake_run_operation(workspace, configured_image, operation, *, timeout=120, **arguments):
        calls.append(operation)
        return SandboxResult(operation, b"main\n", b"", 0, False, False, False, "mock-container")

    monkeypatch.setattr("workforce.execution.sandbox_workspace.run_operation", fake_run_operation)
    tools = WorkspaceTools(root, config, sandbox=sandbox)
    result = tools.dispatch("git_commit", {"message": "must not commit"})
    assert not result.ok
    assert "workforce" in result.output
    assert calls == ["git_branch_current"]
