#!/usr/bin/env bash
set -euo pipefail

# Installs Docker Engine on Ubuntu 24.04 and builds the MCP sandbox image.
# Requires sudo privileges.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg

sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

. /etc/os-release
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu %s stable\n' "$(dpkg --print-architecture)" "$VERSION_CODENAME" \
  | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"

# Make current shell usable immediately if possible; future shells/logins will have docker group.
if command -v newgrp >/dev/null 2>&1; then
  echo "Docker installed. Building sandbox image through newgrp docker..."
  SANDBOX_SOURCE_DIR="$SCRIPT_DIR" newgrp docker <<'EOF'
cd "$SANDBOX_SOURCE_DIR"
docker build -f Dockerfile.sandbox -t local-agent-runner:latest .
docker run --rm --network=none local-agent-runner:latest bash -lc 'git --version && rg --version | head -1 && python3 --version'
EOF
else
  echo "Docker installed. Log out/in or run: newgrp docker"
  echo "Then build: cd $SCRIPT_DIR && docker build -f Dockerfile.sandbox -t local-agent-runner:latest ."
fi

echo
echo "Done. Verify with:"
echo "  docker ps"
echo "  docker image inspect local-agent-runner:latest >/dev/null"
echo "  systemctl --user restart local-command-run-mcp-http.service"
