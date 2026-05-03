from __future__ import annotations

from ..sandbox.session import DockerSessionManager, DockerSessionError
from ..workspace import WorkspaceManager, WorkspaceError

sessions = DockerSessionManager()

def create_docker(wm: WorkspaceManager, args: dict) -> dict:
    try:
        ws = wm.get("default")
        res = sessions.create(ws)
        return {"ok": True, "uuid": res["uuid"], "expires_after_idle_sec": res["expires_after_idle_sec"], "note": "Clean isolated Docker session. No host directories are mounted. /workspace is an empty tmpfs."}
    except WorkspaceError as e:
        return {"ok": False, "error_type": e.error_type, "message": e.message}
    except DockerSessionError as e:
        return {"ok": False, "error_type": e.error_type, "message": e.message}
