#!/usr/bin/env bash
#
# Ragnarök – Pi Setup-Skript
# Baut nach einem frischen Flash die komplette Installation wieder auf.
#
# VORAUSSETZUNG (vor dem Ausführen): diese 3 Dateien liegen im Home (~) des Pi,
# per scp vom Mac rübergeschoben:
#   - config.yaml                                  (deine LinkTap/Kamera-Secrets)
#   - d240518f-b78f-4f0f-95a1-e9e44070cada.json    (cloudflared credentials)
#   - config.yml                                   (cloudflared tunnel config)
#
# Ausführen mit:  bash setup.sh
#
set -euo pipefail

# ---- HIER ANPASSEN ----------------------------------------------------------
REPO_URL="https://github.com/marc-gille-sepehri/pidgeon-ragnarok"
PROJECT_DIR="$HOME/pidgeon-ragnarok"
TUNNEL_CRED="d240518f-b78f-4f0f-95a1-e9e44070cada.json"
# -----------------------------------------------------------------------------

USER_NAME="$(whoami)"
echo ">>> Ragnarök-Setup als Benutzer: $USER_NAME"

# 1) System aktualisieren + Basiswerkzeuge
echo ">>> [1/6] System-Update + Pakete"
sudo apt update
sudo apt full-upgrade -y
sudo apt install -y git python3-pip python3-venv

# 2) Code holen (oder aktualisieren, falls schon da)
echo ">>> [2/6] Code holen"
if [ -d "$PROJECT_DIR/.git" ]; then
  git -C "$PROJECT_DIR" pull
else
  git clone "$REPO_URL" "$PROJECT_DIR"
fi

# 3) venv + Abhängigkeiten
echo ">>> [3/6] venv + pip install"
cd "$PROJECT_DIR"
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip
pip install -e .

# 4) Deine Secrets (config.yaml + .env) an ihren Platz
echo ">>> [4/6] config.yaml + .env platzieren"
if [ -f "$HOME/config.yaml" ]; then
  cp "$HOME/config.yaml" "$PROJECT_DIR/config.yaml"
  echo "    config.yaml kopiert."
else
  echo "    WARNUNG: ~/config.yaml nicht gefunden – bitte manuell anlegen!"
fi
if [ -f "$HOME/.env" ]; then
  cp "$HOME/.env" "$PROJECT_DIR/.env"
  echo "    .env kopiert."
else
  echo "    WARNUNG: ~/.env nicht gefunden – die App startet ohne LinkTap-Secrets NICHT!"
fi

# 5) cloudflared installieren + System-Config + Pfad-Fix
echo ">>> [5/6] cloudflared"
if ! command -v cloudflared >/dev/null 2>&1; then
  curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64 -o /tmp/cloudflared
  sudo install /tmp/cloudflared /usr/local/bin/cloudflared
fi
sudo mkdir -p /etc/cloudflared
sudo cp "$HOME/$TUNNEL_CRED" /etc/cloudflared/
sudo cp "$HOME/config.yml" /etc/cloudflared/config.yml
# credentials-file im config.yml auf den System-Pfad umbiegen (egal was vorher drinstand)
sudo sed -i "s#^credentials-file:.*#credentials-file: /etc/cloudflared/$TUNNEL_CRED#" /etc/cloudflared/config.yml
sudo cloudflared service install
sudo systemctl enable --now cloudflared

# 6) App als systemd-Dienst
echo ">>> [6/6] ragnarok.service anlegen"
sudo tee /etc/systemd/system/ragnarok.service >/dev/null <<EOF
[Unit]
Description=Ragnarok Pigeon Deterrent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER_NAME
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/.venv/bin/ragnarok serve
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now ragnarok

echo
echo ">>> Fertig. Status:"
sudo systemctl --no-pager --lines=3 status ragnarok cloudflared || true
echo
echo ">>> Test: https://ragnarok.pidgeon-ragnarok.net vom Handy aufrufen."
echo ">>> Denk an Cloudflare Access (Login-Schranke) im Dashboard!"
