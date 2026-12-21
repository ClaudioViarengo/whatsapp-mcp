#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
export PATH="$PWD/.tools/go/bin:$PWD/.tools/bin:$PATH"
for tool in go gcc uv openssl socat; do command -v "$tool" >/dev/null; done
uv sync --locked --project whatsapp-mcp-server
(
  cd whatsapp-bridge
  go test -buildvcs=false -mod=readonly ./...
  go build -buildvcs=false -mod=readonly -o bridge.next .
  mv bridge.next bridge
)
if [[ ${1:-} == --build-only ]]; then exit 0; fi
[[ $(id -un) == admin && "$PWD" == /home/admin/mcp-server/whatsapp-mcp ]] || {
  echo "Controllare utente e directory in LAN.md" >&2
  exit 1
}
ip -4 addr show | grep -q 'inet 192\.168\.5\.100/24 '
chmod 700 .
mkdir -p lan
chmod 700 lan
if [[ ! -e lan/login.env ]]; then
  password=$(openssl rand -hex 16)
  printf 'WHATSAPP_LOGIN_PASSWORD=%s\n' "$password" > lan/login.env
fi
if [[ ! -e lan/access.env ]]; then
  token=$(openssl rand -hex 32)
  printf 'WHATSAPP_MCP_TOKEN=%s\n' "$token" > lan/access.env
fi
if [[ ! -e lan/server.key && ! -e lan/whatsapp-mcp.crt ]]; then
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 365 \
    -subj '/CN=WhatsApp MCP LAN' -addext 'subjectAltName=IP:192.168.5.100' \
    -addext 'basicConstraints=critical,CA:FALSE' -addext 'extendedKeyUsage=serverAuth' \
    -keyout lan/server.key -out lan/whatsapp-mcp.crt
fi
test -s lan/server.key
openssl x509 -in lan/whatsapp-mcp.crt -checkend 0 -noout
chmod 600 lan/{login.env,access.env,server.key}
services=(whatsapp-bridge whatsapp-mcp whatsapp-mcp-auth whatsapp-mcp-lan whatsapp-login-lan)
for service in "${services[@]}"; do
  sudo install -m 644 "units/$service.service" /etc/systemd/system/
done
sudo systemctl daemon-reload
sudo systemctl enable "${services[@]}"
sudo systemctl restart "${services[@]}"
