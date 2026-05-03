from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .workspace import Workspace, WorkspaceManager

DEFAULT_AUDIT_PATH = "~/.local/share/local-workspace-agent/audit.jsonl"

class Config:
    def __init__(self, data: dict[str, Any]):
        self.data = data
        self.server_name = data.get("server", {}).get("name", "local-workspace-agent")
        self.logging_enabled = data.get("logging", {}).get("enabled", True)
        self.audit_path = Path(os.path.expanduser(data.get("logging", {}).get("path", DEFAULT_AUDIT_PATH)))
        self.allow_write_file = data.get("policy", {}).get("mutation", {}).get("allow_write_file", True)
        self.allow_apply_patch = data.get("policy", {}).get("mutation", {}).get("allow_apply_patch", True)
        self.workspaces = self._load_workspaces(data)

    def _load_workspaces(self, data: dict[str, Any]) -> WorkspaceManager:
        configured = data.get("workspaces") or {}
        if not configured:
            configured = {
                "default": {
                    "root": os.environ.get("LOCAL_WORKSPACE_ROOT", os.getcwd()),
                    "sandbox_image": os.environ.get("LOCAL_SANDBOX_IMAGE", "local-agent-runner:latest"),
                }
            }
        workspaces: dict[str, Workspace] = {}
        for name, raw in configured.items():
            workspaces[name] = Workspace(
                name=name,
                root=Path(os.path.expanduser(raw["root"])),
                sandbox_image=raw.get("sandbox_image", "local-agent-runner:latest"),
                network=raw.get("network", "disabled"),
                default_timeout_sec=int(raw.get("default_timeout_sec", 30)),
                max_timeout_sec=int(raw.get("max_timeout_sec", 120)),
                max_output_bytes=int(raw.get("max_output_bytes", 20_000)),
            )
        return WorkspaceManager(workspaces)

def load_config(path: str | None = None) -> Config:
    path = path or os.environ.get("LOCAL_COMMAND_RUN_MCP_CONFIG")
    if not path:
        return Config({})
    p = Path(os.path.expanduser(path))
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        return Config(json.loads(text))
    try:
        import yaml  # type: ignore
        return Config(yaml.safe_load(text) or {})
    except ImportError as e:
        raise RuntimeError("YAML config requires PyYAML; use JSON config or install pyyaml") from e
