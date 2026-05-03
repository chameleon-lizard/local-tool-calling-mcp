from __future__ import annotations

import shlex

from ..sandbox.session import DockerSessionManager, DockerSessionError, safe_rel_path
from ..workspace import WorkspaceManager, WorkspaceError, is_secret_path

sessions = DockerSessionManager()

def search_files(wm: WorkspaceManager, args: dict) -> dict:
    container_uuid = args.get("container_uuid")
    if not container_uuid:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid is required. Call create_docker first."}
    query = args.get("query")
    if not query:
        return {"ok": False, "error_type": "invalid_arguments", "message": "query is required"}
    try:
        ws = wm.get("default")
        rel = safe_rel_path(args.get("path", "."))
        glob = args.get("glob")
        max_results = min(int(args.get("max_results", 50)), 500)
        parts = ["rg", "--line-number", "--no-heading", "--color=never", "--hidden", "--glob", "!/.git/**", "--glob", "!.env", "--glob", "!.env.*", "--glob", "!*.pem", "--glob", "!*.key", "--glob", "!credentials.json", "--glob", "!secrets.y*ml"]
        if glob:
            parts += ["--glob", str(glob)]
        parts += [str(query), rel]
        proc = sessions.exec(ws, container_uuid, " ".join(shlex.quote(x) for x in parts), ".", 20)
        matches = []
        for line in proc.stdout.splitlines():
            parts2 = line.split(":", 2)
            if len(parts2) != 3 or is_secret_path(parts2[0]):
                continue
            matches.append({"path": parts2[0], "line": int(parts2[1]) if parts2[1].isdigit() else 0, "preview": parts2[2][:500]})
            if len(matches) >= max_results:
                break
        return {"ok": True, "matches": matches, "truncated": len(matches) >= max_results, "container_uuid": container_uuid}
    except (WorkspaceError, DockerSessionError) as e:
        return {"ok": False, "error_type": getattr(e, "error_type", "sandbox_error"), "message": getattr(e, "message", str(e))}
