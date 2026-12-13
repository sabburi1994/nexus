"""Nexus QA: run a generated pytest suite for real in a subprocess.

This executes model generated code on the local machine. It is bounded by a timeout and runs
with a reduced environment (no cloud credentials or API keys from the parent process), but it
is not a sandbox: only run it on workspaces whose generator you trust, never on code a remote
visitor can steer.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DEFAULT_TEST_TIMEOUT_S = 120.0
DEFAULT_FRONTEND_TIMEOUT_S = 180.0
DEFAULT_SANDBOX_IMAGE = "python:3.12-slim"
SandboxMode = Literal["none", "docker"]
_OUTPUT_TAIL_CHARS = 4000

# Variables the interpreter and pytest need; everything else (credentials, API keys,
# cloud project settings) stays out of the generated code's environment.
_PASSTHROUGH_ENV = (
    "PATH",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "VIRTUAL_ENV",
)

_SUMMARY_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)")


class TestRunResult(BaseModel):
    """Outcome of one real pytest run against a generated workspace."""

    __test__ = False  # not a pytest test class

    executed: bool = Field(description="True if pytest was started")
    passed: bool = Field(description="True only if pytest exited 0")
    exit_code: int | None = None
    timed_out: bool = False
    tests_passed: int = 0
    tests_failed: int = 0
    tests_errored: int = 0
    duration_s: float = 0.0
    command: str = ""
    output_tail: str = Field(default="", description="Last part of the combined pytest output")

    @property
    def summary(self) -> str:
        if not self.executed:
            return "generated tests not executed"
        if self.timed_out:
            return f"generated tests timed out after {self.duration_s:.0f}s"
        if self.exit_code == 5:
            return "no tests collected from the generated suite"
        counts = f"{self.tests_passed} passed, {self.tests_failed} failed, {self.tests_errored} errors"
        return f"generated tests {'passed' if self.passed else 'FAILED'} ({counts}, exit {self.exit_code})"


def _child_env(backend_dir: Path) -> dict[str, str]:
    env = {k: v for k in _PASSTHROUGH_ENV if (v := os.environ.get(k)) is not None}
    env["PYTHONPATH"] = str(backend_dir / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _parse_counts(output: str) -> tuple[int, int, int]:
    passed = failed = errored = 0
    for num, kind in _SUMMARY_COUNT.findall(output):
        if kind == "passed":
            passed = int(num)
        elif kind == "failed":
            failed = int(num)
        elif kind.startswith("error"):
            errored = int(num)
    return passed, failed, errored


def build_docker_pytest_command(
    backend_dir: Path,
    *,
    sandbox_image: str = DEFAULT_SANDBOX_IMAGE,
    docker_bin: str = "docker",
) -> list[str]:
    """Build a hardened, network-disabled Docker command to execute generated pytest suites."""
    mount_src = str(backend_dir.resolve())
    return [
        docker_bin,
        "run",
        "--rm",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=128m",
        "--memory=512m",
        "--cpus=1",
        "--pids-limit=128",
        "-e",
        "DATABASE_URL=sqlite:////tmp/test.db",
        "-e",
        "PYTHONPATH=/workspace/src",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "PYTHONIOENCODING=utf-8",
        "-v",
        f"{mount_src}:/workspace:ro",
        "-w",
        "/workspace",
        sandbox_image,
        "python",
        "-m",
        "pytest",
        "tests",
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        "--rootdir=/workspace",
        "--confcutdir=/workspace",
    ]


def run_generated_tests(
    backend_dir: Path,
    timeout_s: float = DEFAULT_TEST_TIMEOUT_S,
    *,
    sandbox: SandboxMode = "none",
    sandbox_image: str = DEFAULT_SANDBOX_IMAGE,
) -> TestRunResult:
    """Run ``pytest tests`` inside ``backend_dir`` (the generated ``backend/`` folder).

    When ``sandbox="none"`` (default), uses the current interpreter with a reduced environment
    and fresh SQLite database. When ``sandbox="docker"``, runs pytest inside a network-disabled,
    read-only, resource-capped ephemeral container.
    """
    backend_dir = backend_dir.resolve()
    if sandbox not in ("none", "docker"):
        raise ValueError(f"Unsupported sandbox mode: {sandbox!r} (expected 'none' or 'docker')")

    if sandbox == "docker":
        docker_bin = shutil.which("docker")
        cmd = build_docker_pytest_command(backend_dir, sandbox_image=sandbox_image, docker_bin=docker_bin or "docker")
        command = " ".join(cmd)
        if not (backend_dir / "tests").is_dir():
            return TestRunResult(executed=False, passed=False, command=command, output_tail="no tests/ directory")
        if not docker_bin:
            return TestRunResult(
                executed=False,
                passed=False,
                command=command,
                output_tail="docker CLI not found in PATH; install Docker or use --sandbox none",
            )
        started = time.perf_counter()
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            partial = exc.stdout or ""
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", errors="replace")
            return TestRunResult(
                executed=True,
                passed=False,
                timed_out=True,
                duration_s=time.perf_counter() - started,
                command=command,
                output_tail=partial[-_OUTPUT_TAIL_CHARS:],
            )
        except OSError as exc:
            return TestRunResult(
                executed=False, passed=False, command=command, output_tail=f"could not start docker: {exc}"
            )
        output = (proc.stdout or "") + (proc.stderr or "")
        passed_n, failed_n, errored_n = _parse_counts(output)
        return TestRunResult(
            executed=True,
            passed=proc.returncode == 0,
            exit_code=proc.returncode,
            tests_passed=passed_n,
            tests_failed=failed_n,
            tests_errored=errored_n,
            duration_s=time.perf_counter() - started,
            command=command,
            output_tail=output[-_OUTPUT_TAIL_CHARS:],
        )

    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests",
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        f"--rootdir={backend_dir}",
        f"--confcutdir={backend_dir}",
    ]
    command = " ".join(cmd[1:])
    if not (backend_dir / "tests").is_dir():
        return TestRunResult(executed=False, passed=False, command=command, output_tail="no tests/ directory")

    # Every run gets a fresh, empty database: the healing loop rewrites the models between runs, and
    # SQLAlchemy's create_all never alters an existing table, so a database left by an earlier run
    # fails with "no such column" (seen in the real model benchmark). Generated apps read
    # DATABASE_URL (the full stack prompt requires it).
    scratch = tempfile.TemporaryDirectory(prefix="nexus_qa_db_", ignore_cleanup_errors=True)
    env = _child_env(backend_dir)
    env["DATABASE_URL"] = "sqlite:///" + (Path(scratch.name) / "test.db").as_posix()
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            cwd=backend_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout or ""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        return TestRunResult(
            executed=True,
            passed=False,
            timed_out=True,
            duration_s=time.perf_counter() - started,
            command=command,
            output_tail=partial[-_OUTPUT_TAIL_CHARS:],
        )
    except OSError as exc:
        return TestRunResult(
            executed=False, passed=False, command=command, output_tail=f"could not start pytest: {exc}"
        )
    finally:
        scratch.cleanup()

    output = (proc.stdout or "") + (proc.stderr or "")
    passed_n, failed_n, errored_n = _parse_counts(output)
    return TestRunResult(
        executed=True,
        passed=proc.returncode == 0,
        exit_code=proc.returncode,
        tests_passed=passed_n,
        tests_failed=failed_n,
        tests_errored=errored_n,
        duration_s=time.perf_counter() - started,
        command=command,
        output_tail=output[-_OUTPUT_TAIL_CHARS:],
    )


def run_frontend_checks(
    frontend_dir: Path,
    timeout_s: float = DEFAULT_FRONTEND_TIMEOUT_S,
    *,
    install_deps: bool = True,
) -> TestRunResult:
    """Typecheck (``tsc --noEmit``) and build (``vite build``) a generated React frontend.

    Used by ``NexusITTeam(check_frontend=True)`` to feed TypeScript/Vite errors into the
    closed-loop self-healer so ``App.tsx`` and ``api.ts`` are automatically repaired.
    """
    frontend_dir = frontend_dir.resolve()
    npm_bin = shutil.which("npm.cmd") if os.name == "nt" else shutil.which("npm")
    npx_bin = shutil.which("npx.cmd") if os.name == "nt" else shutil.which("npx")
    command = "npx tsc --noEmit && npm run build"

    if not (frontend_dir / "package.json").is_file():
        return TestRunResult(
            executed=False,
            passed=False,
            command=command,
            output_tail="no frontend/package.json found",
        )
    if not npm_bin or not npx_bin:
        return TestRunResult(
            executed=False,
            passed=False,
            command=command,
            output_tail="npm/npx not found in PATH; install Node.js to run frontend verification",
        )

    env = {k: v for k in _PASSTHROUGH_ENV if (v := os.environ.get(k)) is not None}
    env["CI"] = "true"
    started = time.perf_counter()
    outputs: list[str] = []

    steps: list[tuple[str, list[str]]] = []
    if install_deps and not (frontend_dir / "node_modules").is_dir():
        steps.append(("npm install", [npm_bin, "install", "--no-audit", "--no-fund"]))
    steps.append(("tsc --noEmit", [npx_bin, "--no-install", "tsc", "--noEmit"]))
    steps.append(("npm run build", [npm_bin, "run", "build"]))

    checks_passed = 0
    for label, step_cmd in steps:
        remaining = max(5.0, timeout_s - (time.perf_counter() - started))
        try:
            proc = subprocess.run(
                step_cmd,
                cwd=frontend_dir,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=remaining,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            partial = exc.stdout or ""
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", errors="replace")
            outputs.append(f"[{label}] TIMEOUT\n{partial}")
            return TestRunResult(
                executed=True,
                passed=False,
                timed_out=True,
                tests_passed=checks_passed,
                tests_failed=1,
                duration_s=time.perf_counter() - started,
                command=command,
                output_tail="\n".join(outputs)[-_OUTPUT_TAIL_CHARS:],
            )
        except OSError as exc:
            return TestRunResult(
                executed=False,
                passed=False,
                duration_s=time.perf_counter() - started,
                command=command,
                output_tail=f"could not start {label}: {exc}",
            )

        step_out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            outputs.append(f"[{label} exit={proc.returncode}]\n{step_out}")
            return TestRunResult(
                executed=True,
                passed=False,
                exit_code=proc.returncode,
                tests_passed=checks_passed,
                tests_failed=1,
                duration_s=time.perf_counter() - started,
                command=command,
                output_tail="\n".join(outputs)[-_OUTPUT_TAIL_CHARS:],
            )
        if label != "npm install":
            checks_passed += 1
        outputs.append(f"[{label}] OK")

    return TestRunResult(
        executed=True,
        passed=True,
        exit_code=0,
        tests_passed=checks_passed,
        tests_failed=0,
        tests_errored=0,
        duration_s=time.perf_counter() - started,
        command=command,
        output_tail="\n".join(outputs)[-_OUTPUT_TAIL_CHARS:],
    )
