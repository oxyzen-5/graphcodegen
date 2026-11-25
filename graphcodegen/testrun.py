"""Run the generated app's pytest suite inside a staging worktree, so review shows real results.

Each project gets its own virtualenv at ``<project>/venv`` (outside the app repo). It is
created on first use and re-synced whenever requirements.txt changes. Tests run with a
timeout and their output tail is kept on the run record.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel

TestStatus = Literal["passed", "failed", "error", "skipped"]
ProgressFn = Callable[[str], None]

# Always installed next to the app's own requirements: the runner and FastAPI's TestClient backend.
BASE_PACKAGES = ["pytest", "httpx"]
OUTPUT_TAIL = 200

_summary_re = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)")


class TestResult(BaseModel):
    __test__ = False  # not a pytest test class

    status: TestStatus
    summary: str = ""
    passed: int = 0
    failed: int = 0
    errors: int = 0
    duration: float = 0.0
    output: str = ""


class TestRunner:
    """Runs pytest for a worktree. ``python`` skips the per-project venv (used by graphcodegen's own tests)."""

    __test__ = False

    def __init__(self, python: str | None = None, timeout: float = 300, install_timeout: float = 600):
        self.python = python
        self.timeout = timeout
        self.install_timeout = install_timeout

    def run(self, project_path: Path, worktree: Path, on_event: ProgressFn | None = None) -> TestResult:
        emit = on_event or (lambda _m: None)
        tests_dir = worktree / "tests"
        if not tests_dir.is_dir() or not any(tests_dir.rglob("test_*.py")):
            return TestResult(status="skipped", summary="No tests in tests/ to run")

        start = time.time()
        try:
            python = self.python or self._ensure_env(project_path / "venv", worktree, emit)
        except EnvError as exc:
            return TestResult(status="error", summary="Could not prepare the test environment", output=_tail(str(exc)))

        emit("Running pytest…")
        # The worktree comes first on the path, so tests import the code under review, not an installed copy.
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": os.pathsep.join(p for p in (str(worktree), os.environ.get("PYTHONPATH", "")) if p)}
        env.pop("VIRTUAL_ENV", None)
        try:
            proc = subprocess.run(
                [python, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", "tests"],
                cwd=worktree,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode(errors="replace")
            return TestResult(
                status="error", summary=f"pytest timed out after {self.timeout:.0f}s", output=_tail(out),
                duration=time.time() - start,
            )  # fmt: skip

        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr.strip() else "")
        result = parse_pytest(output, proc.returncode)
        result.duration = round(time.time() - start, 1)
        result.output = _tail(output)
        emit(f"Tests: {result.summary}")
        return result

    def _ensure_env(self, venv: Path, worktree: Path, emit: ProgressFn) -> str:
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.exists():
            emit("Creating the app's test environment (first run only)…")
            virtualenv = shutil.which("virtualenv")
            cmd = [virtualenv, "-q", str(venv)] if virtualenv else [sys.executable, "-m", "venv", str(venv)]
            _check(cmd, timeout=self.install_timeout)

        requirements = worktree / "requirements.txt"
        reqs = requirements.read_text(encoding="utf-8") if requirements.is_file() else ""
        # No requirements.txt (common in imported code): install the project itself from its packaging file.
        packaging = next((worktree / f for f in ("pyproject.toml", "setup.py") if (worktree / f).is_file()), None)
        pkg_text = packaging.read_text(encoding="utf-8") if packaging and not reqs.strip() else ""
        want = hashlib.sha256((reqs + "|" + pkg_text + "|" + ",".join(BASE_PACKAGES)).encode()).hexdigest()[:16]
        stamp = venv / ".graphcodegen-requirements"
        if not stamp.is_file() or stamp.read_text().strip() != want:
            emit("Installing the app's dependencies…")
            cmd = [str(python), "-m", "pip", "install", "-q", "--disable-pip-version-check", *BASE_PACKAGES]
            if reqs.strip():
                cmd += ["-r", str(requirements)]
            elif pkg_text:
                # Non-editable: the worktree is temporary. Code under test is imported from the worktree itself.
                cmd += [str(worktree)]
            _check(cmd, timeout=self.install_timeout)
            stamp.write_text(want + "\n")
        return str(python)


class EnvError(RuntimeError):
    pass


def _check(cmd: list[str], timeout: float) -> None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise EnvError(f"{' '.join(cmd[:4])}… timed out after {timeout:.0f}s") from exc
    except OSError as exc:
        raise EnvError(str(exc)) from exc
    if proc.returncode != 0:
        raise EnvError(f"$ {' '.join(cmd)}\n{proc.stdout}\n{proc.stderr}")


def parse_pytest(output: str, returncode: int) -> TestResult:
    """Turn pytest's exit code and final summary line into a TestResult."""
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    summary_line = next((ln for ln in reversed(lines) if _summary_re.search(ln) or "no tests ran" in ln), "")
    counts: dict[str, int] = {}
    for n, word in _summary_re.findall(summary_line):
        key = "errors" if word.startswith("error") else word
        counts[key] = counts.get(key, 0) + int(n)
    summary = summary_line.strip("= ").strip() or f"pytest exited {returncode}"

    if returncode == 0:
        status: TestStatus = "passed"
    elif returncode == 1:
        status = "failed"
    elif returncode == 5:
        status, summary = "skipped", "pytest collected no tests"
    else:
        # 2 = interrupted (usually collection/import errors), 3 = internal error, 4 = usage error.
        status = "error"
    return TestResult(
        status=status, summary=summary, passed=counts.get("passed", 0), failed=counts.get("failed", 0),
        errors=counts.get("errors", 0),
    )  # fmt: skip


def _tail(text: str, n: int = OUTPUT_TAIL) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-n:])
