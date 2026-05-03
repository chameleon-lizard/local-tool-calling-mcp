from __future__ import annotations

import shlex

from ..sandbox.session import DockerSessionManager, DockerSessionError, safe_rel_path
from ..workspace import WorkspaceManager, WorkspaceError

sessions = DockerSessionManager()

def _run_git(wm: WorkspaceManager, container_uuid: str, args: list[str]):
    ws = wm.get("default")
    return sessions.exec(ws, container_uuid, "git " + " ".join(shlex.quote(a) for a in args), ".", 20)

def git_status(wm: WorkspaceManager, args: dict) -> dict:
    container_uuid = args.get("container_uuid")
    if not container_uuid:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid is required. Call create_docker first."}
    try:
        branch_res = _run_git(wm, container_uuid, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = branch_res.stdout.strip() if branch_res.exit_code == 0 else ""
        proc = _run_git(wm, container_uuid, ["status", "--porcelain=v1"])
        if proc.exit_code != 0:
            return {"ok": False, "error_type": "sandbox_error", "message": proc.stderr.strip() or proc.stdout.strip()}
        changed = []
        for line in proc.stdout.splitlines():
            if not line: continue
            status = line[:2].strip() or "modified"
            path = line[3:]
            if " -> " in path: path = path.split(" -> ", 1)[1]
            changed.append({"path": path, "status": status})
        return {"ok": True, "branch": branch, "clean": not changed, "changed_files": changed, "container_uuid": container_uuid}
    except (WorkspaceError, DockerSessionError) as e:
        return {"ok": False, "error_type": getattr(e, "error_type", "sandbox_error"), "message": getattr(e, "message", str(e))}

def git_diff(wm: WorkspaceManager, args: dict) -> dict:
    container_uuid = args.get("container_uuid")
    if not container_uuid:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid is required. Call create_docker first."}
    try:
        rel = safe_rel_path(args.get("path", "."))
        staged = bool(args.get("staged", False))
        max_bytes = int(args.get("max_bytes", 30000))
        git_args = ["diff"] + (["--staged"] if staged else []) + ["--", rel]
        proc = _run_git(wm, container_uuid, git_args)
        diff = proc.stdout
        raw = diff.encode("utf-8", errors="replace")
        truncated = len(raw) > max_bytes
        if truncated:
            diff = raw[:max_bytes].decode("utf-8", errors="replace") + "\n...[diff truncated]"
        return {"ok": proc.exit_code == 0, "diff": diff, "truncated": truncated, "container_uuid": container_uuid}
    except (WorkspaceError, DockerSessionError) as e:
        return {"ok": False, "error_type": e.error_type, "message": e.message}
