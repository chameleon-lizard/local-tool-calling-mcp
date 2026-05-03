from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

class AuditLogger:
    def __init__(self, enabled: bool, path: Path):
        self.enabled = enabled
        self.path = path
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, *, workspace: str, tool: str, input: dict[str, Any], decision: str, duration_ms: int | None = None, exit_code: int | None = None, stdout: str = "", stderr: str = "") -> None:
        if not self.enabled:
            return
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "workspace": workspace,
            "tool": tool,
            "input": scrub(input),
            "decision": decision,
            "duration_ms": duration_ms,
            "exit_code": exit_code,
            "stdout_sha256": sha(stdout) if stdout else None,
            "stderr_sha256": sha(stderr) if stderr else None,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()

def scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if any(s in k.lower() for s in ["content", "secret", "token", "password"]) else scrub(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str) and len(value) > 1000:
        return value[:1000] + "...[truncated]"
    return value
