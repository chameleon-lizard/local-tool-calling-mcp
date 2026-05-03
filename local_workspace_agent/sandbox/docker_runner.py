from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .output_filter import redact, truncate
from ..workspace import Workspace

@dataclass
class CommandResult:
    ok: bool
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool
    output_truncated: bool
    stdout_bytes: int
    stderr_bytes: int
    stdout_truncated: bool
    stderr_truncated: bool
    error_type: str | None = None
    message: str | None = None

class DockerRunner:
    def run(self, ws: Workspace, cmd: str, cwd: Path, timeout_sec: int) -> CommandResult:
        rel_cwd = cwd.resolve().relative_to(ws.resolved_root)
        docker_cmd = [
            "docker", "run", "--rm",
            "--network=none" if ws.network == "disabled" else "--network=bridge",
            "--memory=4g", "--cpus=4", "--pids-limit=256",
            "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
            "-v", f"{ws.resolved_root}:/workspace:rw",
            "-w", "/workspace" if str(rel_cwd) == "." else f"/workspace/{rel_cwd}",
            "--user", f"{os.getuid()}:{os.getgid()}",
            ws.sandbox_image,
            "bash", "-lc", cmd,
        ]
        started = time.monotonic()
        try:
            proc = subprocess.run(docker_cmd, text=True, capture_output=True, timeout=timeout_sec, env={"PATH": os.environ.get("PATH", "")})
            duration = int((time.monotonic() - started) * 1000)
            stdout = redact(proc.stdout)
            stderr = redact(proc.stderr)
            stdout, st, sb = truncate(stdout, ws.max_output_bytes // 2)
            stderr, et, eb = truncate(stderr, ws.max_output_bytes // 2)
            return CommandResult(proc.returncode == 0, proc.returncode, stdout, stderr, duration, False, st or et, sb, eb, st, et)
        except subprocess.TimeoutExpired as e:
            duration = int((time.monotonic() - started) * 1000)
            stdout = redact(e.stdout or "") if isinstance(e.stdout, str) else ""
            stderr = redact(e.stderr or "") if isinstance(e.stderr, str) else ""
            stdout, st, sb = truncate(stdout, ws.max_output_bytes // 2)
            stderr, et, eb = truncate(stderr, ws.max_output_bytes // 2)
            return CommandResult(False, None, stdout, stderr, duration, True, st or et, sb, eb, st, et, "timeout", f"Command timed out after {timeout_sec}s.")
        except FileNotFoundError:
            duration = int((time.monotonic() - started) * 1000)
            return CommandResult(False, None, "", "", duration, False, False, 0, 0, False, False, "sandbox_error", "Docker executable not found. Install Docker or configure a compatible sandbox.")
