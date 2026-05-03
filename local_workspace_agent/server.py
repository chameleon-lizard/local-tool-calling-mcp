from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import traceback
from typing import Any, Callable

from .audit import AuditLogger
from .config import load_config
from .tools.command import run_command
from .tools.docker import create_docker
from .tools.files import list_files, present_file, read_file, write_file
from .tools.git import git_diff, git_status
from .tools.patch import apply_patch
from .sandbox.session import DockerSessionManager
from .tools.search import search_files

OUTPUT_FRAMED = True

def read_message() -> dict[str, Any] | None:
    global OUTPUT_FRAMED
    headers: dict[str, str] = {}
    first = sys.stdin.buffer.readline()
    if first == b"":
        return None
    stripped = first.strip()
    # MCP stdio normally uses Content-Length framing, but some bridges emit
    # newline-delimited JSON to child processes. Support both so autodiscovery
    # works through supergateway and direct stdio clients.
    if stripped.startswith(b"{"):
        OUTPUT_FRAMED = False
        return json.loads(stripped.decode("utf-8"))
    line = first.decode("ascii", errors="replace").strip()
    while True:
        if line:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.lower()] = v.strip()
        else:
            break
        nxt = sys.stdin.buffer.readline()
        if nxt == b"":
            return None
        line = nxt.decode("ascii", errors="replace").strip()
    length = int(headers.get("content-length", "0"))
    if length <= 0:
        return None
    body = sys.stdin.buffer.read(length)
    return json.loads(body.decode("utf-8"))


def send_message(msg: dict[str, Any]) -> None:
    data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if OUTPUT_FRAMED:
        sys.stdout.buffer.write(f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data)
    else:
        sys.stdout.buffer.write(data + b"\n")
    sys.stdout.buffer.flush()


def json_schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or []}


def tool_defs() -> list[dict[str, Any]]:
    cu = {"type": "string", "description": "UUID returned by create_docker. Required for every tool after creating a clean Docker session."}
    return [
        {"name": "create_docker", "description": "Create a clean isolated Docker session and return its container_uuid. No host directories are mounted. /workspace starts empty on tmpfs. Call this only when you do not already have a valid container_uuid. Reuse the same container_uuid across multi-turn dialogues and subsequent tool calls; do not create a new Docker container every turn. The container is removed after 15 minutes of inactivity.", "inputSchema": json_schema({})},
        {"name": "list_files", "description": "List files/directories inside the clean Docker session's /workspace. Requires container_uuid from create_docker. Reuse the same container_uuid across multi-turn dialogues while it remains valid. Does not access host files.", "inputSchema": json_schema({"container_uuid": cu, "path": {"type": "string", "default": "."}, "max_depth": {"type": "integer", "default": 2}, "include_hidden": {"type": "boolean", "default": False}}, ["container_uuid"])},
        {"name": "read_file", "description": "Read a text file from the clean Docker session's /workspace. Requires container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid. Does not access host files.", "inputSchema": json_schema({"container_uuid": cu, "path": {"type": "string"}, "start_line": {"type": "integer", "default": 1}, "max_lines": {"type": "integer", "default": 200}}, ["container_uuid", "path"])},
        {"name": "present_file", "description": "Retrieve any file from the clean Docker session and present its bytes as text to the model. Requires container_uuid. Absolute paths are read from the container root; relative paths are read from /workspace. Does not access host files.", "inputSchema": json_schema({"container_uuid": cu, "path": {"type": "string"}, "max_bytes": {"type": "integer", "default": 1048576}}, ["container_uuid", "path"])},
        {"name": "write_file", "description": "Create or overwrite a file inside the clean Docker session's /workspace. Requires container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid. Does not write host files.", "inputSchema": json_schema({"container_uuid": cu, "path": {"type": "string"}, "content": {"type": "string"}}, ["container_uuid", "path", "content"])},
        {"name": "apply_patch", "description": "Apply a unified diff with git apply inside the clean Docker session's /workspace. Requires container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid. Does not access host files.", "inputSchema": json_schema({"container_uuid": cu, "patch": {"type": "string"}, "dry_run": {"type": "boolean", "default": False}}, ["container_uuid", "patch"])},
        {"name": "search_files", "description": "Search text by running ripgrep inside the clean Docker session's /workspace. Requires container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid. Does not access host files.", "inputSchema": json_schema({"container_uuid": cu, "query": {"type": "string"}, "path": {"type": "string", "default": "."}, "glob": {"type": "string"}, "max_results": {"type": "integer", "default": 50}}, ["container_uuid", "query"])},
        {"name": "run_command", "description": "Run an allowed non-interactive command inside the clean Docker session. No host directories are mounted and network is disabled by default. Requires container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid; do not create a new Docker container every turn.", "inputSchema": json_schema({"container_uuid": cu, "cmd": {"type": "string"}, "cwd": {"type": "string", "default": "."}, "timeout_sec": {"type": "integer", "default": 30}, "reason": {"type": "string"}}, ["container_uuid", "cmd"])},
        {"name": "git_status", "description": "Run git status inside the clean Docker session's /workspace. Requires container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid.", "inputSchema": json_schema({"container_uuid": cu}, ["container_uuid"])},
        {"name": "git_diff", "description": "Run git diff inside the clean Docker session's /workspace. Requires container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid.", "inputSchema": json_schema({"container_uuid": cu, "path": {"type": "string", "default": "."}, "staged": {"type": "boolean", "default": False}, "max_bytes": {"type": "integer", "default": 30000}}, ["container_uuid"])},
    ]

def approval_granted(params: dict[str, Any]) -> bool:
    # Tool arguments are model-controlled. Only trusted MCP metadata added by
    # the client UI after an explicit user action may satisfy approval.
    truthy = {True, "true", "yes", "1", "accept", "accepted", "approve", "approved"}

    def approved_obj(obj: Any) -> bool:
        if not isinstance(obj, dict):
            return False
        for key in ("approved", "accepted", "user_approved", "userApproved", "approvalAccepted"):
            if obj.get(key) in truthy or str(obj.get(key, "")).lower() in truthy:
                return True
        for key in ("action", "decision", "approval", "approval_action"):
            if str(obj.get(key, "")).lower() in truthy:
                return True
        return False

    meta = params.get("_meta") or {}
    if approved_obj(meta):
        return True
    if isinstance(meta, dict):
        return any(approved_obj(v) for v in meta.values())
    return False

PROMPTS = [
    {"name": "debug_test_failure", "description": "Workflow for fixing failing tests.", "arguments": [{"name": "test_command", "required": True}, {"name": "target", "required": True}]},
    {"name": "implement_feature", "description": "Workflow for implementing a small feature.", "arguments": [{"name": "target", "required": True}]},
    {"name": "review_diff", "description": "Review current workspace diff.", "arguments": []},
]

class Server:
    def __init__(self, config_path: str | None):
        self.config = load_config(config_path)
        self.audit = AuditLogger(self.config.logging_enabled, self.config.audit_path)
        self._start_session_cleanup_thread()
        self.tools: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "create_docker": lambda a: create_docker(self.config.workspaces, a),
            "list_files": lambda a: list_files(self.config.workspaces, a),
            "read_file": lambda a: read_file(self.config.workspaces, a),
            "present_file": lambda a: present_file(self.config.workspaces, a),
            "write_file": lambda a: write_file(self.config.workspaces, a, self.config.allow_write_file),
            "apply_patch": lambda a: apply_patch(self.config.workspaces, a, self.config.allow_apply_patch),
            "search_files": lambda a: search_files(self.config.workspaces, a),
            "run_command": lambda a: run_command(self.config.workspaces, a),
            "git_status": lambda a: git_status(self.config.workspaces, a),
            "git_diff": lambda a: git_diff(self.config.workspaces, a),
        }

    def _start_session_cleanup_thread(self) -> None:
        def loop() -> None:
            manager = DockerSessionManager()
            while True:
                try:
                    manager.cleanup()
                except Exception:
                    pass
                time.sleep(60)
        threading.Thread(target=loop, daemon=True).start()

    def handle(self, req: dict[str, Any]) -> dict[str, Any] | None:
        if "id" not in req:
            return None
        try:
            method = req.get("method")
            params = req.get("params") or {}
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "serverInfo": {"name": self.config.server_name, "version": "0.1.0"}, "capabilities": {"tools": {}, "resources": {}, "prompts": {}}}
            elif method == "tools/list":
                result = {"tools": tool_defs()}
            elif method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                if name not in self.tools:
                    result = {"content": [{"type": "text", "text": json.dumps({"ok": False, "error_type": "invalid_arguments", "message": f"Unknown tool {name}"})}], "isError": True}
                else:
                    if approval_granted(params):
                        args = dict(args)
                        args["__approved"] = True
                    out = self.tools[name](args)
                    self.audit.log(workspace=args.get("workspace", "default"), tool=name, input=args, decision=("allowed" if out.get("ok") else out.get("error_type", "failed")), duration_ms=out.get("duration_ms"), exit_code=out.get("exit_code"), stdout=out.get("stdout", ""), stderr=out.get("stderr", ""))
                    result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "isError": not bool(out.get("ok"))}
            elif method == "resources/list":
                result = {"resources": self.resources_list()}
            elif method == "resources/read":
                result = self.read_resource(params.get("uri", ""))
            elif method == "prompts/list":
                result = {"prompts": PROMPTS}
            elif method == "prompts/get":
                result = self.get_prompt(params.get("name"), params.get("arguments") or {})
            else:
                return {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": f"Method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": req["id"], "result": result}
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            return {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32603, "message": str(e)}}

    def resources_list(self) -> list[dict[str, Any]]:
        # Do not advertise host paths/config as resources. This server is intended
        # to expose only clean Docker sessions so model state does not learn host
        # filesystem details.
        return []

    def read_resource(self, uri: str) -> dict[str, Any]:
        data = {"ok": False, "error_type": "resources_disabled", "message": "Resources are disabled to avoid exposing host paths or configuration to the model."}
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]}

    def get_prompt(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "debug_test_failure":
            text = f"""You are debugging a local project through MCP tools.\n\nFirst call create_docker only if you do not already have a valid container_uuid. Reuse the same container_uuid across multi-turn dialogues and every later tool call while it remains valid.\nThen inspect git status.\nThen run the provided test command.\nRead only the files needed to understand the failure.\nMake the smallest patch that fixes the issue.\nRun the relevant tests again.\nBefore final answer, inspect git diff and summarize changed files.\n\nTest command: {args.get('test_command', 'pytest -q')}\nTarget: {args.get('target', '')}"""
        elif name == "implement_feature":
            text = f"First call create_docker only if you do not already have a valid container_uuid. Reuse the same container_uuid across multi-turn dialogues and every later tool call while it remains valid. Inspect git status, search/read relevant files, make a small patch, run relevant tests, inspect git diff, then summarize. Target: {args.get('target', '')}"
        elif name == "review_diff":
            text = "First call create_docker only if you do not already have a valid container_uuid. Reuse the same container_uuid across multi-turn dialogues while it remains valid. Inspect git status and git diff. Review changed files for correctness, risks, and missing tests."
        else:
            text = "Unknown prompt."
        return {"description": name, "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}

    def serve(self) -> None:
        while True:
            req = read_message()
            if req is None:
                break
            resp = self.handle(req)
            if resp is not None:
                send_message(resp)

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config")
    args = parser.parse_args()
    Server(args.config).serve()

if __name__ == "__main__":
    main()
