#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -f .env ]; then
  set -a
  source .env
  set +a
fi

export DEMO_CUSTOMER="${DEMO_CUSTOMER:-9876543210}"
PORT="${PORT:-8000}"

echo "🚀 Starting Kirana MCP Server + 4 MCP Servers on port $PORT..."
.venv/bin/python run_demo.py &
SERVER_PID=$!

cleanup() {
  echo ""
  echo "🛑 Stopping Kirana MCP Server..."
  kill "$SERVER_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

sleep 2
echo "🌐 Starting Cloudflare Tunnel for Twilio WhatsApp Webhook..."
echo "👉 Paste the https://<...>.trycloudflare.com/webhook/twilio URL below into:"
echo "   Twilio Console -> Messaging -> Try it out -> Send a WhatsApp message -> Sandbox settings -> 'When a message comes in' (HTTP POST)"
echo ""

cloudflared tunnel --url "http://127.0.0.1:${PORT}"
