from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest


@pytest.mark.parametrize(
    ("changed_file", "required", "target"),
    [
        ("Dockerfile", True, "dev"),
        ("uv.lock", True, "dev"),
        ("website/package-lock.json", True, "dev"),
        ("website/vendor/manifest.json", True, "dev"),
        ("compose.mongodb.yaml", True, "dev"),
        ("scripts/smoke-mongodb.sh", True, "dev"),
        ("README.md", False, "dev"),
        ("tgdrive/web/app.py", False, "dev"),
        ("tgdrive/web/app.py", True, "main"),
    ],
)
def test_container_detection_compares_the_whole_pr(
    tmp_path: Path, changed_file: str, required: bool, target: str
) -> None:
    workflow = (
        Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
    ).read_text(encoding="utf-8")
    step = workflow.split("id: container_changes\n", 1)[1]
    script = dedent(step.split("run: |\n", 1)[1].split("\n            - name:", 1)[0])

    def git(*args: str) -> None:
        subprocess.run(  # noqa: S603 - fixed Git commands in an isolated repository
            [  # noqa: S607 - standard Git executable in an isolated repository
                "git",
                "-c",
                "user.name=CI test",
                "-c",
                "user.email=ci@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "--initial-branch=main")
    (tmp_path / "base.txt").write_text("base\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Base")
    git("switch", "-c", "dependency")
    changed = tmp_path / changed_file
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text("updated\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Update dependency")
    (tmp_path / "followup.txt").write_text("unrelated\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Unrelated follow-up")
    git("switch", "main")
    git("merge", "--no-ff", "dependency", "-m", "Synthetic PR merge")

    output = tmp_path / "output.txt"
    subprocess.run(  # noqa: S603 - trusted workflow script and synthetic repository
        ["bash", "-e", "-c", script],  # noqa: S607 - standard Bash executable
        cwd=tmp_path,
        env={
            **os.environ,
            "GITHUB_BASE_REF": target,
            "GITHUB_OUTPUT": str(output),
        },
        check=True,
        capture_output=True,
    )

    assert output.read_text(encoding="utf-8") == f"required={str(required).lower()}\n"


def _step_script(name: str) -> str:
    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    step = workflow.split(f"name: {name}\n", 1)[1]
    return dedent(re.split(r"\n {0,12}\S", step.split("run: |\n", 1)[1], maxsplit=1)[0])


@pytest.mark.parametrize(
    ("needed", "result", "allowed"),
    [
        ("true", "success", True),
        ("false", "skipped", True),
        ("true", "skipped", False),  # An earlier job failed.
        ("true", "failure", False),
        ("true", "cancelled", False),
        ("", "skipped", False),  # The changes were never compared.
    ],
)
def test_a_missing_image_check_blocks_the_merge(
    needed: str, result: str, allowed: bool
) -> None:
    script = _step_script("Require a working image when this pull request needs one")
    done = subprocess.run(  # noqa: S603 - trusted workflow script
        ["bash", "-e", "-c", script],  # noqa: S607 - standard Bash executable
        env={**os.environ, "REQUIRED": needed, "RESULT": result},
        capture_output=True,
    )
    assert (done.returncode == 0) is allowed


def test_every_backend_test_file_runs_in_exactly_one_part(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    script = _step_script("Run tests with coverage and isolated MongoDB")
    choose = script.split("mapfile", 1)[0]
    chosen: list[str] = []
    for part in ("1", "2", "3", "4"):
        subprocess.run(  # noqa: S603 - trusted workflow script
            ["bash", "-e", "-o", "pipefail", "-c", choose],  # noqa: S607
            cwd=root,
            env={**os.environ, "PART": part, "RUNNER_TEMP": str(tmp_path)},
            check=True,
        )
        files = (tmp_path / "test-files").read_text(encoding="utf-8").splitlines()
        assert files
        chosen += files
    found = (root / "tests").rglob("test_*.py")
    assert sorted(chosen) == sorted(path.relative_to(root).as_posix() for path in found)


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        ("first", ["one.txt", "two.txt"]),
        ("", ["two.txt"]),
        ("0" * 40, ["two.txt"]),
    ],
)
def test_focused_browser_checks_cover_every_pushed_commit(
    tmp_path: Path, before: str, expected: list[str]
) -> None:
    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    step = workflow.split("name: Run focused Chromium tests for changes\n", 1)[1]
    script = dedent(step.split("run: |\n", 1)[1].split("\n            - name:", 1)[0])

    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed Git commands in isolated repositories
            [  # noqa: S607 - standard Git executable in isolated repositories
                "git",
                "-c",
                "user.name=CI test",
                "-c",
                "user.email=ci@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    origin = tmp_path / "origin"
    (origin / "scripts").mkdir(parents=True)
    # Record the changed paths instead of selecting and running Chromium tests.
    (origin / "scripts/browser-workflow-tests.sh").write_text(
        'tr "\\0" "\\n" > "$RUNNER_TEMP/paths"\n', encoding="utf-8"
    )
    git(tmp_path, "init", "--initial-branch=dev", str(origin))
    commits = {}
    for name in ("first", "one", "two"):
        (origin / f"{name}.txt").write_text(name, encoding="utf-8")
        git(origin, "add", ".")
        git(origin, "commit", "-m", name)
        commits[name] = git(origin, "rev-parse", "HEAD")
    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", "--depth=2", origin.as_uri(), str(checkout))

    subprocess.run(  # noqa: S603 - trusted workflow script and synthetic repository
        ["bash", "-e", "-o", "pipefail", "-c", script],  # noqa: S607 - standard Bash executable
        cwd=checkout,
        env={
            **os.environ,
            "PUSH_BEFORE": commits.get(before, before),
            "RUNNER_TEMP": str(tmp_path),
        },
        check=True,
        capture_output=True,
    )

    assert (tmp_path / "paths").read_text(encoding="utf-8").splitlines() == expected


@pytest.mark.parametrize(
    ("runs", "skip", "allowed", "message"),
    [
        (["completed success url"], "false", True, "CI passed: url"),
        (
            ["in_progress null url", "", "completed success url"],
            "false",
            True,
            "CI passed: url",
        ),
        (["completed failure url"], "false", False, "CI ended with 'failure'"),
        (["completed cancelled url"], "false", False, "CI ended with 'cancelled'"),
        (["missing null null"], "false", False, "CI has not run for this commit"),
        ([], "true", True, "CI was not checked"),
    ],
)
def test_deployment_image_needs_passing_ci(
    tmp_path: Path, runs: list[str], skip: str, allowed: bool, message: str
) -> None:
    workflow = (
        Path(__file__).resolve().parents[2]
        / ".github/workflows/build-deployment-image.yml"
    ).read_text(encoding="utf-8")
    step = workflow.split("name: Require a passing CI run for this commit\n", 1)[1]
    script = dedent(step.split("run: |\n", 1)[1].split("\n            - id:", 1)[0])
    replies = tmp_path / "replies"
    replies.write_text("".join(run + "\n" for run in runs), encoding="utf-8")
    # Give one prepared answer per call. An empty answer is a failed request.
    gh = tmp_path / "gh"
    gh.write_text(
        """#!/bin/bash
[[ "$*" == *"ci.yml/runs?branch=dev&head_sha=abc&"* ]] || exit 9
reply=$(head -n 1 "$REPLIES")
sed -i 1d "$REPLIES"
[[ -n "$reply" ]] || exit 1
echo "$reply"
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    summary = tmp_path / "summary"

    result = subprocess.run(  # noqa: S603 - trusted workflow script with a stub client
        ["bash", "-e", "-c", script],  # noqa: S607 - standard Bash executable
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_SHA": "abc",
            "GITHUB_STEP_SUMMARY": str(summary),
            "REPLIES": str(replies),
            "SKIP_CI_CHECK": skip,
            "WAIT_SECONDS": "0",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert (result.returncode == 0) is allowed, result.stderr
    written = summary.read_text(encoding="utf-8") if summary.exists() else ""
    assert message in (written if allowed else result.stdout)
    assert replies.read_text(encoding="utf-8") == ""


def test_browser_workflow_patterns_match_tracked_files() -> None:
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        pytest.skip("An extracted source archive has no Git file list")
    script = (root / "scripts/browser-workflow-tests.sh").read_text(encoding="utf-8")
    joined = script.replace("\\\n", "")
    tracked = subprocess.run(
        ["git", "ls-files"],  # noqa: S607 - standard Git executable
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()

    patterns: list[str] = []
    for line in joined.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or not stripped.endswith(")"):
            continue
        if stripped.startswith(("while ", "case ", "if ", "printf ", "esac", "done")):
            continue
        patterns.extend(p.strip() for p in stripped[:-1].split("|") if p.strip())

    assert patterns
    missing_patterns = [
        pattern
        for pattern in patterns
        if not any(fnmatch.fnmatchcase(path, pattern) for path in tracked)
    ]
    assert missing_patterns == []

    emitted_targets: list[str] = []
    for match in re.finditer(r"tests/browser/test_[^\s;'\"]+", joined):
        token = match.group(0)
        brace = re.search(r"\{([^}]+)\}", token)
        if brace:
            prefix, suffix = token[: brace.start()], token[brace.end() :]
            emitted_targets.extend(
                f"{prefix}{item}{suffix}" for item in brace.group(1).split(",")
            )
        else:
            emitted_targets.append(token)

    missing_targets = [
        target
        for target in emitted_targets
        if "*" not in target and not (root / target).is_file()
    ]
    assert missing_targets == []


def test_every_browser_test_is_chosen_for_some_source_file() -> None:
    root = Path(__file__).resolve().parents[2]
    folders = ("website/src", "website/scripts", "tgdrive")
    sources = [
        path.relative_to(root).as_posix()
        for folder in folders
        for path in (root / folder).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]
    chosen = subprocess.run(
        ["bash", "scripts/browser-workflow-tests.sh"],  # noqa: S607 - standard shell
        cwd=root,
        input="".join(path + "\0" for path in sources).encode(),
        capture_output=True,
        check=True,
    ).stdout.decode()
    tests = {
        path.relative_to(root).as_posix()
        for path in (root / "tests/browser").glob("test_*.py")
    }
    assert set(chosen.split("\0")) - {""} == tests
