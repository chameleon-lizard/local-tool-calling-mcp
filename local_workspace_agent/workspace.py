from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

SECRET_DENY_PATTERNS = [
    ".env", ".env.*", "*.pem", "*.key", "id_rsa", "id_ed25519",
    "credentials.json", "secrets.yaml", "secrets.yml",
]
ALLOWED_HIDDEN = {".github", ".gitignore", ".python-version", ".editorconfig", ".gitattributes", ".pre-commit-config.yaml", ".env.example"}

@dataclass(frozen=True)
class Workspace:
    name: str
    root: Path
    sandbox_image: str = "local-agent-runner:latest"
    network: str = "disabled"
    default_timeout_sec: int = 30
    max_timeout_sec: int = 120
    max_output_bytes: int = 20_000

    @property
    def resolved_root(self) -> Path:
        return self.root.resolve()

class WorkspaceError(Exception):
    def __init__(self, error_type: str, message: str):
        super().__init__(message)
        self.error_type = error_type
        self.message = message

class WorkspaceManager:
    def __init__(self, workspaces: dict[str, Workspace]):
        if not workspaces:
            raise ValueError("at least one workspace is required")
        self.workspaces = workspaces

    def get(self, name: str = "default") -> Workspace:
        name = name or "default"
        if name not in self.workspaces:
            # Some MCP clients/model loops invent workspace names such as
            # "workspace" or "shell_session" even when the tool schema default is
            # "default". In a single-workspace server, be forgiving and map any
            # unknown workspace name to the sole configured workspace.
            if len(self.workspaces) == 1:
                return next(iter(self.workspaces.values()))
            available = ", ".join(sorted(self.workspaces))
            raise WorkspaceError("invalid_arguments", f"Unknown workspace '{name}'. Available workspaces: {available}.")
        return self.workspaces[name]

    def resolve(self, workspace: str, user_path: str = ".", *, must_exist: bool = False, deny_secret: bool = True) -> Path:
        ws = self.get(workspace)
        if not user_path:
            user_path = "."
        p = Path(user_path)
        candidate = p if p.is_absolute() else ws.resolved_root / p
        if must_exist:
            try:
                resolved = candidate.resolve(strict=True)
            except FileNotFoundError:
                raise WorkspaceError("invalid_arguments", f"Path '{user_path}' does not exist.")
        else:
            # Resolve existing parent to catch symlink escapes while allowing new files.
            parent = candidate.parent
            try:
                resolved_parent = parent.resolve(strict=True)
            except FileNotFoundError:
                # Walk up to nearest existing parent.
                cur = parent
                missing = []
                while not cur.exists() and cur != cur.parent:
                    missing.append(cur.name)
                    cur = cur.parent
                try:
                    resolved_existing = cur.resolve(strict=True)
                except FileNotFoundError:
                    raise WorkspaceError("invalid_arguments", f"Parent for '{user_path}' does not exist.")
                resolved_parent = resolved_existing.joinpath(*reversed(missing))
            resolved = resolved_parent / candidate.name
        if not is_relative_to(resolved, ws.resolved_root):
            raise WorkspaceError("path_outside_workspace", f"Path '{user_path}' resolves outside workspace.")
        rel = self.relative(ws, resolved)
        if deny_secret and is_secret_path(rel):
            raise WorkspaceError("path_denied", f"Path '{rel}' is denied by secret-file policy.")
        return resolved

    def relative(self, ws: Workspace, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(ws.resolved_root))
        except Exception:
            return str(path.relative_to(ws.resolved_root))

def is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except Exception:
        return False

def is_secret_path(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    basename = parts[-1] if parts else rel_path
    for part in parts:
        if part in {".ssh", ".aws", ".config"}:
            return True
    for pattern in SECRET_DENY_PATTERNS:
        if fnmatch.fnmatch(basename, pattern) or fnmatch.fnmatch(rel_path, pattern):
            return True
    return False

def is_hidden_excluded(rel_path: str, include_hidden: bool) -> bool:
    if include_hidden:
        return False
    for part in Path(rel_path).parts:
        if part.startswith(".") and part not in ALLOWED_HIDDEN:
            return True
    return False

def looks_binary(data: bytes) -> bool:
    if b"\x00" in data:
        return True
    sample = data[:4096]
    if not sample:
        return False
    text = sum(1 for b in sample if b in b"\n\r\t\b" or 32 <= b < 127)
    return text / len(sample) < 0.75
