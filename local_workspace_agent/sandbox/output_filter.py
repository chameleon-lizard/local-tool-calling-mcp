from __future__ import annotations

import re

SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)(password|token|api_key|apikey|secret)\s*=\s*[^\s]+"),
]

def redact(text: str) -> str:
    for pat in SECRET_PATTERNS:
        text = pat.sub(lambda m: m.group(0).split("=")[0] + "=[REDACTED]" if "=" in m.group(0) else "[REDACTED_SECRET]", text)
    return text

def truncate(text: str, max_bytes: int) -> tuple[str, bool, int]:
    raw = text.encode("utf-8", errors="replace")
    size = len(raw)
    if size <= max_bytes:
        return text, False, size
    first = min(4000, max_bytes // 3)
    last = max(0, max_bytes - first - 80)
    out = raw[:first].decode("utf-8", errors="replace") + "\n...\n[output truncated]\n...\n" + raw[-last:].decode("utf-8", errors="replace")
    return out, True, size
