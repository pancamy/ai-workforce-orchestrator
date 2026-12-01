from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

import pytest

from workforce.repository.project_publisher import ProjectBranchPublisher, ProjectPublishError


def run_git(repo: Path, *args: str, check: bool = True) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
        shell=False,
    )
    if check and result.returncode:
        raise AssertionError(result.stderr.decode("utf-8", "replace"))
    return result.stdout


def make_repo(path: Path, *, tracked: dict[str, str] | None = None) -> str:
    path.mkdir()
    run_git(path, "init", "-q", "-b", "main")
    run_git(path, "config", "user.name", "Publisher Test")
    run_git(path, "config", "user.email", "publisher@example.invalid")
    for name, content in (tracked or {"calculator.py": "def add(a, b): return a - b\n"}).items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    run_git(path, "add", "--all")
    run_git(path, "commit", "-q", "-m", "initial")
    return run_git(path, "rev-parse", "HEAD").decode("ascii").strip()


def make_patch(tmp_path: Path, name: str = "calculator.py") -> bytes:
    base = tmp_path / "patch-base"
    make_repo(base, tracked={name: "def add(a, b): return a - b\n"})
    (base / name).write_text("def add(a, b): return a + b\n", encoding="utf-8")
    return run_git(base, "diff", "--", name)


def test_publish_creates_branch_without_changing_checkout_or_head(tmp_path):
    repo = tmp_path / "source"
    head = make_repo(repo)
    patch = make_patch(tmp_path)
    branch = f"workforce/{uuid.uuid4()}"
    publisher = ProjectBranchPublisher(repo)

    published = publisher.publish(expected_head=head, branch=branch, patch=patch,
                                  changed_paths=["calculator.py"])

    assert published.name == branch
    assert run_git(repo, "rev-parse", "HEAD").decode().strip() == head
    assert run_git(repo, "branch", "--show-current").decode().strip() == "main"
    assert run_git(repo, "status", "--porcelain").decode().strip() == ""
    assert run_git(repo, "rev-parse", f"refs/heads/{branch}").decode().strip() == published.commit
    assert run_git(repo, "show", f"{published.commit}:calculator.py").decode() == "def add(a, b): return a + b\n"
    assert run_git(repo, "rev-parse", f"{published.commit}^1").decode().strip() == head


def test_publish_rejects_dirty_tracked_source(tmp_path):
    repo = tmp_path / "source"
    head = make_repo(repo)
    (repo / "calculator.py").write_text("local edit\n", encoding="utf-8")
    with pytest.raises(ProjectPublishError, match="tracked changes"):
        ProjectBranchPublisher(repo).publish(expected_head=head, branch=f"workforce/{uuid.uuid4()}",
                                            patch=make_patch(tmp_path), changed_paths=["calculator.py"])


def test_publish_rejects_changed_source_head(tmp_path):
    repo = tmp_path / "source"
    old_head = make_repo(repo)
    (repo / "extra.txt").write_text("new base\n", encoding="utf-8")
    run_git(repo, "add", "extra.txt")
    run_git(repo, "commit", "-q", "-m", "advance head")
    with pytest.raises(ProjectPublishError, match="HEAD changed"):
        ProjectBranchPublisher(repo).publish(expected_head=old_head, branch=f"workforce/{uuid.uuid4()}",
                                            patch=make_patch(tmp_path), changed_paths=["calculator.py"])


@pytest.mark.parametrize("path", [".env", "src/private_key.py", "../outside.py", "/absolute.py"])
def test_publish_rejects_protected_or_unsafe_paths(tmp_path, path):
    repo = tmp_path / "source"
    head = make_repo(repo)
    with pytest.raises(ProjectPublishError):
        ProjectBranchPublisher(repo).publish(expected_head=head, branch=f"workforce/{uuid.uuid4()}",
                                            patch=make_patch(tmp_path), changed_paths=[path])


def test_publish_rejects_untracked_path_collision(tmp_path):
    repo = tmp_path / "source"
    head = make_repo(repo)
    (repo / "new_module.py").write_text("untracked occupant\n", encoding="utf-8")
    with pytest.raises(ProjectPublishError, match="untracked source file"):
        ProjectBranchPublisher(repo).publish(expected_head=head, branch=f"workforce/{uuid.uuid4()}",
                                            patch=make_patch(tmp_path, "new_module.py"),
                                            changed_paths=["new_module.py"])


def test_publish_rejects_duplicate_or_existing_branch_and_path_mismatch(tmp_path):
    repo = tmp_path / "source"
    head = make_repo(repo)
    publisher = ProjectBranchPublisher(repo)
    branch = f"workforce/{uuid.uuid4()}"
    patch = make_patch(tmp_path)
    with pytest.raises(ProjectPublishError, match="do not match"):
        publisher.publish(expected_head=head, branch=branch, patch=patch, changed_paths=["other.py"])
    run_git(repo, "branch", branch)
    with pytest.raises(ProjectPublishError, match="already exists"):
        publisher.publish(expected_head=head, branch=branch, patch=patch,
                          changed_paths=["calculator.py"])
