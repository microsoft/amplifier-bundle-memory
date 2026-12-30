"""A store that arrives without `.git/`, and a commit that fails, never cost the user data."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import amplifier_memory
from amplifier_memory import _git

SYNCED = b"- [m-001] never use tabs in YAML files\n"
TOPIC = b"YAML style\n- [m-002] two-space indentation\n"
QUOTE = "always rebase before pushing"


def _synced(root: Path) -> Path:
    """Files copied from another device: a MEMORY.md and a topic, no `.git/`."""
    home = root / "synced"
    (home / "topics").mkdir(parents=True)
    (home / "MEMORY.md").write_bytes(SYNCED)
    (home / "topics" / "yaml.md").write_bytes(TOPIC)
    return home


def _save(home: Path) -> amplifier_memory.SaveResult:
    return amplifier_memory.save(QUOTE, QUOTE, "human", "s-1", [QUOTE], home=home)


def _fail_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    """`git commit` exits non-zero after `git add` has already run, for every commit."""
    real = _git.git

    def failing(args: list[str], cwd: Path, *a: object, **kw: object):
        if "commit" in args:
            raise subprocess.CalledProcessError(128, ["git", "commit"], "", "fatal: injected")
        return real(args, cwd, *a, **kw)

    monkeypatch.setattr(_git, "git", failing)


def _index(home: Path) -> str:
    return _git.git(["ls-files", "--stage"], cwd=home).stdout


def test_save_into_a_store_without_git_keeps_what_was_there(tmp_path: Path) -> None:
    home = _synced(tmp_path)

    result = _save(home)

    assert (home / "MEMORY.md").read_bytes() == SYNCED + f"{result.line}\n".encode()
    assert (home / "topics" / "yaml.md").read_bytes() == TOPIC
    assert result.id == "m-003", "an id already in use was issued again"
    assert _git.show_bytes(home, "HEAD~1:MEMORY.md") == SYNCED
    assert _git.show_bytes(home, "HEAD~1:topics/yaml.md") == TOPIC
    assert _git.git(["status", "--porcelain"], cwd=home).stdout == ""


def test_save_into_a_store_inside_another_repository_leaves_that_repository_alone(
    tmp_path: Path,
) -> None:
    _git.init_repo(tmp_path)
    (tmp_path / "MEMORY.md").write_bytes(b"the parent repository's own file\n")
    _git.commit(tmp_path, "parent", ["MEMORY.md"], identity=("t", "t@example.invalid"))
    parent_head = _git.head(tmp_path)
    home = _synced(tmp_path)

    _save(home)

    assert (home / "MEMORY.md").read_bytes().startswith(SYNCED)
    assert (home / ".git").is_dir()
    assert _git.head(tmp_path) == parent_head


def test_an_empty_git_directory_inside_another_repository_is_not_the_stores_own(
    tmp_path: Path,
) -> None:
    _git.init_repo(tmp_path)
    home = _synced(tmp_path)
    (home / ".git").mkdir()
    # The parent tracks the store's usage log: the worst case for the usage migration.
    (home / "usage.jsonl").write_bytes(b"")
    _git.commit(tmp_path, "parent", ["synced/usage.jsonl"], identity=("t", "t@example.invalid"))
    parent_head, parent_index = _git.head(tmp_path), _index(tmp_path)
    assert not _git.is_repo(home)

    amplifier_memory.log_usage("loaded", "MEMORY.md", "s-0", home=home)
    assert (_git.head(tmp_path), _index(tmp_path)) == (parent_head, parent_index)

    result = _save(home)

    assert (_git.head(tmp_path), _index(tmp_path)) == (parent_head, parent_index)
    assert _git.is_repo(home)
    assert _git.show_bytes(home, "HEAD:MEMORY.md") == SYNCED + f"{result.line}\n".encode()


@pytest.mark.parametrize("repo", [False, True], ids=["no-git", "existing-repo-without-head"])
def test_a_failed_adoption_stages_nothing_and_a_retry_completes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo: bool
) -> None:
    home = _synced(tmp_path)
    if repo:
        _git.init_repo(home)
    with monkeypatch.context() as broken:
        _fail_commits(broken)
        with pytest.raises(amplifier_memory.GitFailed):
            amplifier_memory.init(home)

    assert _git.head_or_none(home) is None
    assert _index(home) == ""
    assert (home / "MEMORY.md").read_bytes() == SYNCED
    assert (home / "topics" / "yaml.md").read_bytes() == TOPIC

    retried = amplifier_memory.init(home)

    assert not retried.existed
    assert _git.show_bytes(home, "HEAD:MEMORY.md") == SYNCED
    assert _git.show_bytes(home, "HEAD:topics/yaml.md") == TOPIC
    assert _git.git(["status", "--porcelain"], cwd=home).stdout == ""


def test_a_failed_adoption_keeps_what_was_staged_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _synced(tmp_path)
    _git.init_repo(home)
    _git.add(home, ["MEMORY.md"])
    edited = SYNCED + b"- [m-002] unstaged hand edit\n"
    (home / "MEMORY.md").write_bytes(edited)
    index = _index(home)
    _fail_commits(monkeypatch)

    with pytest.raises(amplifier_memory.GitFailed):
        amplifier_memory.init(home)

    assert (home / "MEMORY.md").read_bytes() == edited
    assert _index(home) == index


@pytest.mark.parametrize("repo", [False, True], ids=["no-git", "untracked-in-empty-repo"])
def test_a_failed_commit_never_removes_a_memory_git_has_not_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo: bool
) -> None:
    home = _synced(tmp_path)
    if repo:
        _git.init_repo(home)
    _fail_commits(monkeypatch)

    with pytest.raises(amplifier_memory.GitFailed):
        _save(home)

    assert (home / "MEMORY.md").read_bytes() == SYNCED
    assert (home / "topics" / "yaml.md").read_bytes() == TOPIC


def test_a_failed_commit_keeps_an_untracked_memory_file_in_a_repository_with_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "store"
    amplifier_memory.init(home)
    _git.git(["rm", "--cached", "-q", "--", "MEMORY.md"], cwd=home)
    _git.commit_index(home, "untrack", identity=("t", "t@example.invalid"))
    (home / "MEMORY.md").write_bytes(SYNCED)
    index = _index(home)
    _fail_commits(monkeypatch)

    with pytest.raises(amplifier_memory.GitFailed):
        _save(home)

    assert (home / "MEMORY.md").read_bytes() == SYNCED
    assert _index(home) == index


@pytest.mark.parametrize("verb", ["save", "edit", "forget"])
def test_a_failed_commit_restores_uncommitted_hand_edits_and_the_index_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    home = tmp_path / "store"
    amplifier_memory.init(home)
    (home / "MEMORY.md").write_bytes(SYNCED + b"- [m-002] staged by hand\n")
    _git.add(home, ["MEMORY.md"])
    # CRLF: the restore is bytes, not a decode and re-encode.
    edited = SYNCED + b"- [m-002] unstaged hand edit\r\n"
    (home / "MEMORY.md").write_bytes(edited)
    index = _index(home)
    _fail_commits(monkeypatch)

    with pytest.raises(amplifier_memory.GitFailed):
        if verb == "save":
            _save(home)
        elif verb == "edit":
            amplifier_memory.edit("m-001", QUOTE, QUOTE, "human", "s-1", [QUOTE], home=home)
        else:
            amplifier_memory.forget("m-001", home=home)

    assert (home / "MEMORY.md").read_bytes() == edited
    assert _index(home) == index


def test_a_disabled_instance_without_git_is_not_initialized(tmp_path: Path) -> None:
    home = _synced(tmp_path)
    (home / "config.yaml").write_text("enabled: false\n", encoding="utf-8")

    with pytest.raises(amplifier_memory.InstanceDisabled):
        _save(home)

    assert not (home / ".git").exists()
    assert (home / "MEMORY.md").read_bytes() == SYNCED


def test_init_and_doctor_do_not_mistake_a_parent_repository_for_the_store(tmp_path: Path) -> None:
    _git.init_repo(tmp_path)
    home = _synced(tmp_path)
    assert not _git.is_repo(home)

    amplifier_memory.init(home)

    assert _git.is_repo(home)
    assert (home / "MEMORY.md").read_bytes() == SYNCED
    assert os.path.isdir(home / ".git")
