#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
export PATH="$HOME/bin:$PATH"

FLASK_PORT=5000
FLASK_LOG="flask.log"
NGROK_LOG="ngrok.log"

FLASK_PID=""
NGROK_PID=""

cleanup() {
  echo
  echo "Shutting down..."
  [[ -n "$NGROK_PID" ]] && kill "$NGROK_PID" 2>/dev/null || true
  [[ -n "$FLASK_PID" ]] && kill "$FLASK_PID" 2>/dev/null || true
  wait 2>/dev/null || true
  echo "Stopped."
}
trap cleanup INT TERM EXIT

if [[ ! -x "venv/bin/python" ]]; then
  echo "venv not found. Run the one-time setup first (see plan)." >&2
  exit 1
fi

if ! command -v ngrok >/dev/null 2>&1; then
  echo "ngrok not found on PATH ($HOME/bin). Run the one-time setup first." >&2
  exit 1
fi

echo "Starting Flask app on port $FLASK_PORT..."
venv/bin/python app.py > "$FLASK_LOG" 2>&1 &
FLASK_PID=$!

for i in $(seq 1 30); do
  if curl -s -o /dev/null "http://127.0.0.1:${FLASK_PORT}/"; then
    break
  fi
  if ! kill -0 "$FLASK_PID" 2>/dev/null; then
    echo "Flask app exited early. Check $FLASK_LOG:" >&2
    tail -n 30 "$FLASK_LOG" >&2
    exit 1
  fi
  sleep 1
done

echo "Starting ngrok tunnel..."
ngrok http "$FLASK_PORT" --log=stdout > "$NGROK_LOG" 2>&1 &
NGROK_PID=$!

PUBLIC_URL=""
for i in $(seq 1 30); do
  PUBLIC_URL=$(curl -s http://127.0.0.1:4040/api/tunnels \
    | python3 -c "import sys,json; d=json.load(sys.stdin); print(next((t['public_url'] for t in d['tunnels'] if t['public_url'].startswith('https')), ''))" 2>/dev/null || true)
  if [[ -n "$PUBLIC_URL" ]]; then
    break
  fi
  if ! kill -0 "$NGROK_PID" 2>/dev/null; then
    echo "ngrok exited early. Check $NGROK_LOG:" >&2
    tail -n 30 "$NGROK_LOG" >&2
    exit 1
  fi
  sleep 1
done

if [[ -z "$PUBLIC_URL" ]]; then
  echo "Timed out waiting for ngrok tunnel URL. Check $NGROK_LOG." >&2
  exit 1
fi

echo
echo "=================================================="
echo " Jetson camera is live at:"
echo " $PUBLIC_URL"
echo "=================================================="
echo
echo "(Press Ctrl+C to stop, or leave running via nohup)"

wait "$FLASK_PID" "$NGROK_PID"
