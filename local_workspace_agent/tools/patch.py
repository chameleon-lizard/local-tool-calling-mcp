from __future__ import annotations

import base64
import re

from ..sandbox.session import DockerSessionManager, DockerSessionError, safe_rel_path
from ..workspace import WorkspaceManager, WorkspaceError, is_secret_path

sessions = DockerSessionManager()
PATH_RE = re.compile(r"^(?:diff --git a/(.*?) b/(.*?)|--- (?:a/)?(.*?)|\+\+\+ (?:b/)?(.*?))\s*$")

def touched_paths(patch: str) -> list[str]:
    paths: set[str] = set()
    for line in patch.splitlines():
        m = PATH_RE.match(line)
        if not m: continue
        for g in m.groups():
            if g and g != "/dev/null": paths.add(g)
    return sorted(paths)

def _patch_cmd(patch: str, dry_run: bool) -> str:
    b64 = base64.b64encode(patch.encode("utf-8")).decode("ascii")
    return "python3 - <<'PY'\nimport base64, pathlib, subprocess, sys\np=pathlib.Path('/tmp/local_workspace_agent.patch')\np.write_bytes(base64.b64decode(" + repr(b64) + "))\ncmd=['git','apply']\n" + ("cmd.append('--check')\n" if dry_run else "") + "cmd.append(str(p))\nr=subprocess.run(cmd,text=True,capture_output=True)\nsys.stdout.write(r.stdout)\nsys.stderr.write(r.stderr)\nsys.exit(r.returncode)\nPY"

def apply_patch(wm: WorkspaceManager, args: dict, allow: bool) -> dict:
    if not allow:
        return {"ok": False, "error_type": "approval_required", "message": "apply_patch is disabled by policy."}
    container_uuid = args.get("container_uuid")
    if not container_uuid:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid is required. Call create_docker first."}
    patch = args.get("patch")
    dry_run = bool(args.get("dry_run", False))
    if not patch:
        return {"ok": False, "error_type": "invalid_arguments", "message": "patch is required"}
    try:
        ws = wm.get("default")
        sessions.get_container(container_uuid)
        files = touched_paths(patch)
        if not files:
            return {"ok": False, "error_type": "invalid_arguments", "message": "No file paths found in patch."}
        for f in files:
            rel = safe_rel_path(f, allow_dot=False)
            if is_secret_path(rel):
                return {"ok": False, "error_type": "path_denied", "message": f"Patch touches denied path '{rel}'."}
        check = sessions.exec(ws, container_uuid, _patch_cmd(patch, True), ".", 20)
        if check.exit_code != 0:
            return {"ok": False, "error_type": "patch_failed", "message": check.stderr.strip() or check.stdout.strip()}
        if not dry_run:
            proc = sessions.exec(ws, container_uuid, _patch_cmd(patch, False), ".", 20)
            if proc.exit_code != 0:
                return {"ok": False, "error_type": "patch_failed", "message": proc.stderr.strip() or proc.stdout.strip()}
        insertions = sum(1 for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++"))
        deletions = sum(1 for l in patch.splitlines() if l.startswith("-") and not l.startswith("---"))
        return {"ok": True, "files_changed": files, "summary": {"insertions": insertions, "deletions": deletions}, "dry_run": dry_run, "container_uuid": container_uuid}
    except (WorkspaceError, DockerSessionError) as e:
        return {"ok": False, "error_type": getattr(e, "error_type", "patch_failed"), "message": getattr(e, "message", str(e))}
