from __future__ import annotations

import shlex
from dataclasses import dataclass

DENY_SUBSTRINGS = [
    "sudo", "su -", "/etc/", "/var/run/docker.sock", "~/.ssh", "~/.aws", "~/.config",
    ".env", "id_rsa", "id_ed25519", "mkfs", "shutdown", "reboot", "systemctl", "launchctl",
]
DENY_BINS = {"sudo", "su", "ssh", "scp", "docker", "podman", "systemctl", "launchctl", "mkfs", "dd", "shutdown", "reboot", "mount"}
APPROVAL_PREFIXES = [
    ["pip", "install"], ["uv", "sync"], ["poetry", "install"], ["npm", "install"],
    ["rm"], ["mv"], ["chmod"], ["chown"], ["git", "checkout"], ["git", "reset"], ["git", "clean"], ["git", "commit"], ["git", "push"], ["curl"], ["wget"],
]
SAFE_PREFIXES = [
    ["ls"], ["pwd"], ["rg"], ["grep"], ["find"], ["cat"], ["pytest"],
    ["python", "-m", "pytest"], ["python3", "-m", "pytest"],
    ["python", "-m", "unittest"], ["python3", "-m", "unittest"],
    ["ruff"], ["mypy"],
    ["npm", "test"], ["npm", "run", "test"], ["cargo", "test"], ["go", "test"],
    ["git", "status"], ["git", "diff"], ["git", "rev-parse"], ["git", "branch"], ["git", "log"],
]

@dataclass
class Decision:
    kind: str  # allowed | denied | approval_required
    message: str = ""

class CommandPolicy:
    def classify(self, cmd: str) -> Decision:
        lowered = cmd.lower()
        for s in DENY_SUBSTRINGS:
            if s.lower() in lowered:
                return Decision("denied", f"Command denied: contains dangerous reference '{s}'.")
        try:
            parts = shlex.split(cmd)
        except ValueError as e:
            return Decision("denied", f"Command denied: cannot parse shell command: {e}")
        if not parts:
            return Decision("denied", "Command denied: empty command.")
        if any(tok in {"|", "&&", "||", ";", "`"} for tok in parts) or "$(" in cmd:
            return Decision("approval_required", "Shell composition requires user approval.")
        exe = parts[0].split("/")[-1]
        if exe in DENY_BINS:
            return Decision("denied", f"Command denied: executable '{exe}' is not allowed.")
        for prefix in APPROVAL_PREFIXES:
            if startswith(parts, prefix):
                return Decision("approval_required", f"This command requires user approval: {' '.join(prefix)}")
        for prefix in SAFE_PREFIXES:
            if startswith(parts, prefix):
                return Decision("allowed")
        return Decision("approval_required", f"Command requires approval because executable '{exe}' is not in the auto-allow list.")

def startswith(parts: list[str], prefix: list[str]) -> bool:
    return len(parts) >= len(prefix) and parts[:len(prefix)] == prefix
