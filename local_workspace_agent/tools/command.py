from __future__ import annotations

from ..policy import CommandPolicy
from ..sandbox.session import DockerSessionManager, DockerSessionError, safe_rel_path
from ..tools.git import git_status
from ..workspace import WorkspaceManager, WorkspaceError

policy = CommandPolicy()
sessions = DockerSessionManager()

def run_command(wm: WorkspaceManager, args: dict) -> dict:
    cmd = args.get("cmd")
    if not cmd:
        return {"ok": False, "error_type": "invalid_arguments", "message": "cmd is required"}
    container_uuid = args.get("container_uuid")
    if not container_uuid:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid is required. Call create_docker first."}
    try:
        ws = wm.get("default")
        cwd = safe_rel_path(args.get("cwd", "."))
        decision = policy.classify(cmd)
        if decision.kind == "denied":
            return {"ok": False, "error_type": "command_denied", "message": decision.message}
        if decision.kind == "approval_required" and not is_approved(args):
            return {"ok": False, "error_type": "approval_required", "message": decision.message + ". Ask the user to approve or run it manually."}
        timeout = min(int(args.get("timeout_sec", ws.default_timeout_sec)), ws.max_timeout_sec)
        before = git_status(wm, {"container_uuid": container_uuid})
        result = sessions.exec(ws, container_uuid, cmd, cwd, timeout)
        after = git_status(wm, {"container_uuid": container_uuid})
        changed = after.get("changed_files", []) if after.get("ok") else []
        unexpected = before.get("ok") and after.get("ok") and before.get("changed_files") != after.get("changed_files")
        out = result.__dict__.copy()
        out["container_uuid"] = container_uuid
        out["changed_files"] = changed
        out["unexpected_mutation"] = bool(unexpected)
        if result.error_type:
            out["ok"] = False
        return out
    except (WorkspaceError, DockerSessionError) as e:
        return {"ok": False, "error_type": e.error_type, "message": e.message}

def is_approved(args: dict) -> bool:
    # __approved is set by server.py only after trusted MCP metadata confirms a
    # user approval. Never trust approval-looking raw tool arguments.
    truthy = {True, "true", "yes", "1", "accept", "accepted", "approve", "approved"}
    value = args.get("__approved")
    return value in truthy or str(value).lower() in truthy
