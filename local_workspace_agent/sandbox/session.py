from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
import fcntl
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .output_filter import redact, truncate
from .docker_runner import CommandResult
from ..workspace import Workspace

SESSION_TTL_SEC = 15 * 60
STATE_PATH = Path(os.path.expanduser("~/.local/share/local-workspace-agent/docker-sessions.json"))

class DockerSessionError(Exception):
    def __init__(self, error_type: str, message: str):
        super().__init__(message)
        self.error_type = error_type
        self.message = message

class DockerSessionManager:
    def __init__(self, state_path: Path = STATE_PATH):
        self.state_path = state_path
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.state_path.with_suffix(".lock")

    def create(self, ws: Workspace) -> dict[str, Any]:
        self.cleanup()
        sid = str(uuid.uuid4())
        cmd = [
            "docker", "run", "-d",
            "--label", "local_workspace_agent=true",
            "--label", f"local_workspace_agent.uuid={sid}",
            "--network=none" if ws.network == "disabled" else "--network=bridge",
            "--memory=4g", "--cpus=4", "--pids-limit=256",
            "--cap-drop=ALL",
            "--security-opt", "no-new-privileges",
            "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m,mode=1777",
            "--tmpfs", "/workspace:rw,nosuid,nodev,size=1g,mode=1777",
            "--init",
            "--stop-timeout=5",
            "-w", "/workspace",
            "--user", f"{os.getuid()}:{os.getgid()}",
            ws.sandbox_image,
            "bash", "-lc", "while true; do sleep 60; done",
        ]
        try:
            proc = subprocess.run(cmd, text=True, capture_output=True, timeout=30)
        except FileNotFoundError as e:
            raise DockerSessionError("sandbox_error", "Docker executable not found.") from e
        if proc.returncode != 0:
            raise DockerSessionError("sandbox_error", proc.stderr.strip() or proc.stdout.strip() or "Failed to create Docker container.")
        cid = proc.stdout.strip()
        with self._state_lock():
            state = self._load_unlocked()
            state[sid] = {"container_id": cid, "created_at": time.time(), "last_used": time.time()}
            self._save_unlocked(state)
        return {"uuid": sid, "container_id": cid, "expires_after_idle_sec": SESSION_TTL_SEC}

    def exec(self, ws: Workspace, sid: str, cmd: str, cwd: str = ".", timeout_sec: int = 30) -> CommandResult:
        self.cleanup()
        cid = self.get_container(sid)
        workdir = container_workdir(cwd)
        docker_cmd = ["docker", "exec", "-u", f"{os.getuid()}:{os.getgid()}", "-w", workdir, cid, "bash", "-lc", cmd]
        started = time.monotonic()
        try:
            proc = subprocess.run(docker_cmd, text=True, capture_output=True, timeout=timeout_sec)
            duration = int((time.monotonic() - started) * 1000)
            self.touch(sid)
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
            return CommandResult(False, None, "", "", duration, False, False, 0, 0, False, False, "sandbox_error", "Docker executable not found.")

    def get_container(self, sid: str) -> str:
        if not sid:
            raise DockerSessionError("invalid_arguments", "container_uuid is required. Call create_docker first.")
        with self._state_lock():
            state = self._load_unlocked()
            rec = state.get(sid)
        stale_message = "Container with this UUID does not exist, probably it is a stale container. Create a new one to call tools."
        if not rec:
            raise DockerSessionError("invalid_arguments", stale_message)
        if time.time() - float(rec.get("last_used", 0)) > SESSION_TTL_SEC:
            self._rm(rec.get("container_id"))
            with self._state_lock():
                state = self._load_unlocked()
                state.pop(sid, None)
                self._save_unlocked(state)
            raise DockerSessionError("invalid_arguments", stale_message)
        cid = rec.get("container_id")
        proc = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", cid], text=True, capture_output=True, timeout=10)
        if proc.returncode != 0 or proc.stdout.strip() != "true":
            with self._state_lock():
                state = self._load_unlocked()
                state.pop(sid, None)
                self._save_unlocked(state)
            raise DockerSessionError("sandbox_error", stale_message)
        self.touch(sid)
        return cid

    def touch(self, sid: str) -> None:
        with self._state_lock():
            state = self._load_unlocked()
            if sid in state:
                state[sid]["last_used"] = time.time()
                self._save_unlocked(state)

    def cleanup(self) -> None:
        with self._state_lock():
            state = self._load_unlocked()
            now = time.time()
            changed = False
            for sid, rec in list(state.items()):
                if now - float(rec.get("last_used", 0)) > SESSION_TTL_SEC:
                    self._rm(rec.get("container_id"))
                    state.pop(sid, None)
                    changed = True
            if changed:
                self._save_unlocked(state)

    def _rm(self, cid: str | None) -> None:
        if cid:
            subprocess.run(["docker", "rm", "-f", cid], text=True, capture_output=True, timeout=20)

    def _load(self) -> dict[str, Any]:
        with self._state_lock():
            return self._load_unlocked()

    def _save(self, state: dict[str, Any]) -> None:
        with self._state_lock():
            self._save_unlocked(state)

    @contextmanager
    def _state_lock(self):
        with self.lock_path.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _load_unlocked(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_unlocked(self, state: dict[str, Any]) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

def container_workdir(cwd: str | None) -> str:
    cwd = cwd or "."
    p = Path(cwd)
    if p.is_absolute():
        raise DockerSessionError("path_outside_workspace", "cwd must be relative to the container workspace.")
    parts = []
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise DockerSessionError("path_outside_workspace", "cwd cannot contain '..'.")
        parts.append(part)
    return "/workspace" if not parts else "/workspace/" + "/".join(parts)

def safe_rel_path(path: str | None, *, allow_dot: bool = True) -> str:
    path = path or "."
    p = Path(path)
    if p.is_absolute():
        raise DockerSessionError("path_outside_workspace", "path must be relative to the container workspace.")
    parts = []
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise DockerSessionError("path_outside_workspace", "path cannot contain '..'.")
        parts.append(part)
    if not parts:
        if allow_dot:
            return "."
        raise DockerSessionError("invalid_arguments", "path cannot be empty")
    return "/".join(parts)
