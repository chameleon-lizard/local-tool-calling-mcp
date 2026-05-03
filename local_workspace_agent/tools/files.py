from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ..sandbox.session import DockerSessionManager, DockerSessionError, safe_rel_path
from ..workspace import WorkspaceManager, WorkspaceError, is_secret_path

sessions = DockerSessionManager()

def _ws(wm: WorkspaceManager):
    return wm.get("default")

def _py(code: str) -> str:
    return "python3 - <<'PY'\n" + code + "\nPY"

def list_files(wm: WorkspaceManager, args: dict) -> dict:
    container_uuid = args.get("container_uuid")
    if not container_uuid:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid is required. Call create_docker first."}
    try:
        ws = _ws(wm)
        rel = safe_rel_path(args.get("path", "."))
        max_depth = int(args.get("max_depth", 2))
        include_hidden = bool(args.get("include_hidden", False))
        code = f'''
import json, os
from pathlib import Path
base = Path('/workspace').resolve()
root = (base / {rel!r}).resolve()
if not str(root).startswith(str(base)):
    print(json.dumps({{"ok": False, "error_type": "path_outside_workspace", "message": "path escapes /workspace"}})); raise SystemExit
if not root.is_dir():
    print(json.dumps({{"ok": False, "error_type": "invalid_arguments", "message": "path must be a directory"}})); raise SystemExit
entries=[]; truncated=False
base_depth=len(root.relative_to(base).parts)
include_hidden={include_hidden!r}; max_depth={max_depth!r}
allowed_hidden={{'.github','.gitignore','.python-version','.editorconfig','.gitattributes','.pre-commit-config.yaml','.env.example'}}
for p in sorted(root.rglob('*')):
    r=str(p.relative_to(base))
    if len(p.relative_to(base).parts)-base_depth > max_depth: continue
    if not include_hidden and any(part.startswith('.') and part not in allowed_hidden for part in p.relative_to(base).parts): continue
    item={{'path':r,'type':'directory' if p.is_dir() else 'file'}}
    if p.is_file(): item['size_bytes']=p.stat().st_size
    entries.append(item)
    if len(entries)>=1000: truncated=True; break
print(json.dumps({{'ok': True, 'entries': entries, 'truncated': truncated}}))
'''
        res = sessions.exec(ws, container_uuid, _py(code), ".", 20)
        data = json.loads(res.stdout.strip() or "{}")
        data["container_uuid"] = container_uuid
        return data
    except (WorkspaceError, DockerSessionError, json.JSONDecodeError) as e:
        return {"ok": False, "error_type": getattr(e, "error_type", "sandbox_error"), "message": getattr(e, "message", str(e))}

def read_file(wm: WorkspaceManager, args: dict) -> dict:
    container_uuid = args.get("container_uuid")
    path = args.get("path")
    if not container_uuid or not path:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid and path are required"}
    try:
        ws = _ws(wm)
        rel = safe_rel_path(path, allow_dot=False)
        if is_secret_path(rel):
            return {"ok": False, "error_type": "path_denied", "message": "Path is denied by secret-file policy."}
        start_line = max(1, int(args.get("start_line", 1)))
        max_lines = max(1, min(int(args.get("max_lines", 200)), 2000))
        code = f'''
import json
from pathlib import Path
base=Path('/workspace').resolve(); p=(base/{rel!r}).resolve()
if not str(p).startswith(str(base)):
 print(json.dumps({{"ok":False,"error_type":"path_outside_workspace","message":"path escapes /workspace"}})); raise SystemExit
if not p.is_file():
 print(json.dumps({{"ok":False,"error_type":"invalid_arguments","message":"path must be a file"}})); raise SystemExit
raw=p.read_bytes()
if b'\\x00' in raw[:8192]:
 print(json.dumps({{"ok":False,"error_type":"binary_file","message":"Binary files are not readable by default."}})); raise SystemExit
lines=raw.decode('utf-8','replace').splitlines()
start={start_line}; maxl={max_lines}; selected=lines[start-1:start-1+maxl]
end=start+len(selected)-1 if selected else start-1
print(json.dumps({{'ok':True,'path':{rel!r},'start_line':start,'end_line':end,'content':'\\n'.join(selected),'truncated':end < len(lines)}}))
'''
        res = sessions.exec(ws, container_uuid, _py(code), ".", 20)
        data = json.loads(res.stdout.strip() or "{}")
        data["container_uuid"] = container_uuid
        return data
    except (WorkspaceError, DockerSessionError, json.JSONDecodeError) as e:
        return {"ok": False, "error_type": getattr(e, "error_type", "sandbox_error"), "message": getattr(e, "message", str(e))}

def present_file(wm: WorkspaceManager, args: dict) -> dict:
    container_uuid = args.get("container_uuid")
    path = args.get("path")
    if not container_uuid or not path:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid and path are required"}
    if "\x00" in str(path):
        return {"ok": False, "error_type": "invalid_arguments", "message": "path cannot contain NUL bytes"}
    try:
        max_bytes = max(1, min(int(args.get("max_bytes", 1024 * 1024)), 5 * 1024 * 1024))
    except (TypeError, ValueError):
        return {"ok": False, "error_type": "invalid_arguments", "message": "max_bytes must be an integer"}
    docker_path = str(path)
    if not docker_path.startswith("/"):
        rel = safe_rel_path(docker_path, allow_dot=False)
        docker_path = "/workspace/" + rel
    started = time.monotonic()
    tmpdir = tempfile.mkdtemp(prefix="present-file-")
    try:
        _ws(wm)
        cid = sessions.get_container(container_uuid)
        dest = os.path.join(tmpdir, "file")
        proc = subprocess.run(["docker", "cp", "-L", f"{cid}:{docker_path}", dest], text=True, capture_output=True, timeout=30)
        duration_ms = int((time.monotonic() - started) * 1000)
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "Failed to copy file from Docker container.").strip()
            return {"ok": False, "error_type": "sandbox_error", "message": msg, "duration_ms": duration_ms, "container_uuid": container_uuid}
        copied = Path(dest)
        if copied.is_dir():
            return {"ok": False, "error_type": "invalid_arguments", "message": "path must be a file, not a directory", "duration_ms": duration_ms, "container_uuid": container_uuid}
        if not copied.is_file():
            return {"ok": False, "error_type": "invalid_arguments", "message": "path must be a file", "duration_ms": duration_ms, "container_uuid": container_uuid}
        size = copied.stat().st_size
        with copied.open("rb") as f:
            raw = f.read(max_bytes + 1)
        truncated = len(raw) > max_bytes
        if truncated:
            raw = raw[:max_bytes]
        content = raw.decode("utf-8", "replace")
        return {"ok": True, "path": docker_path, "size_bytes": size, "content": content, "encoding": "utf-8-replacement", "truncated": truncated, "duration_ms": duration_ms, "container_uuid": container_uuid}
    except (WorkspaceError, DockerSessionError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error_type": getattr(e, "error_type", "sandbox_error"), "message": getattr(e, "message", str(e)), "container_uuid": container_uuid}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def write_file(wm: WorkspaceManager, args: dict, allow: bool) -> dict:
    if not allow:
        return {"ok": False, "error_type": "approval_required", "message": "write_file is disabled by policy."}
    container_uuid = args.get("container_uuid")
    path = args.get("path")
    content = args.get("content")
    if not container_uuid or not path or content is None:
        return {"ok": False, "error_type": "invalid_arguments", "message": "container_uuid, path and content are required"}
    try:
        ws = _ws(wm)
        rel = safe_rel_path(path, allow_dot=False)
        if is_secret_path(rel):
            return {"ok": False, "error_type": "path_denied", "message": "Path is denied by secret-file policy."}
        b64 = base64.b64encode(str(content).encode()).decode()
        code = f'''
import base64, json
from pathlib import Path
base=Path('/workspace').resolve(); p=(base/{rel!r}).resolve()
if not str(p).startswith(str(base)):
 print(json.dumps({{"ok":False,"error_type":"path_outside_workspace","message":"path escapes /workspace"}})); raise SystemExit
p.parent.mkdir(parents=True, exist_ok=True)
data=base64.b64decode({b64!r})
p.write_bytes(data)
print(json.dumps({{'ok':True,'path':{rel!r},'bytes_written':len(data)}}))
'''
        res = sessions.exec(ws, container_uuid, _py(code), ".", 20)
        data = json.loads(res.stdout.strip() or "{}")
        data["container_uuid"] = container_uuid
        return data
    except (WorkspaceError, DockerSessionError, json.JSONDecodeError) as e:
        return {"ok": False, "error_type": getattr(e, "error_type", "sandbox_error"), "message": getattr(e, "message", str(e))}
