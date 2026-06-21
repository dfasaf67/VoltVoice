#!/usr/bin/env bash
# VoltVoice — go-live: öffentlichen Tunnel hochziehen + ElevenLabs-Agent re-provisionieren,
# damit ElevenLabs die Tool-Webhooks (identify/get_legal_basis/...) erreicht.
#
#   ./go_live.sh cloudflared   # Wegwerf-Quick-Tunnel (kein Account) — Default
#   ./go_live.sh funnel        # Tailscale Funnel (stabile URL, braucht Tailnet-ACL)
set -euo pipefail
MODE="${1:-cloudflared}"
ROOT="$(cd "$(dirname "$0")" && pwd)"
BACKEND="$ROOT/backend"
ENVF="$BACKEND/.env"
CF="/home/janni/bin/cloudflared"

curl -sf http://127.0.0.1:8400/api/health >/dev/null \
  || { echo "FEHLER: Backend nicht auf :8400 erreichbar — erst uvicorn starten."; exit 1; }

PUB=""
if [ "$MODE" = "funnel" ]; then
  tailscale funnel --bg 8400 || { echo "Funnel fehlgeschlagen — Tailnet-ACL prüfen."; exit 1; }
  PUB="$(tailscale funnel status 2>/dev/null | grep -oE 'https://[^ ]+' | head -1)"
else
  LOG="/tmp/vv_cloudflared.log"; : > "$LOG"
  nohup "$CF" tunnel --url http://127.0.0.1:8400 >"$LOG" 2>&1 &
  echo "cloudflared startet (Log: $LOG)…"
  for i in $(seq 1 40); do
    PUB="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$LOG" | head -1 || true)"
    [ -n "$PUB" ] && break
    sleep 1
  done
fi
[ -z "$PUB" ] && { echo "FEHLER: keine öffentliche URL erhalten."; exit 1; }
echo "Öffentliche URL: $PUB"

# PUBLIC_BASE_URL in .env setzen
if grep -q '^PUBLIC_BASE_URL=' "$ENVF"; then
  sed -i "s#^PUBLIC_BASE_URL=.*#PUBLIC_BASE_URL=$PUB#" "$ENVF"
else
  echo "PUBLIC_BASE_URL=$PUB" >> "$ENVF"
fi

# Agent re-provisionieren (frischer Prozess liest die neue .env)
cd "$BACKEND" && ./.venv/bin/python provision_agent.py
echo
echo "FERTIG. ElevenLabs-Agent → $PUB/voice/tools/*"
echo "Tunnel läuft im Hintergrund; zum Beenden: pkill -f 'cloudflared tunnel' (bzw. tailscale funnel reset)."
