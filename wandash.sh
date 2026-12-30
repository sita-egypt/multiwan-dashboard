#!/bin/sh
# Multi-WAN dashboard on Linux / Android (Termux, Homedroid, Raspberry Pi...). Python 3 only, no packages.
#   ./wandash.sh            run in this terminal (asks for the router passwords the first time)
#   ./wandash.sh start      run in the background, log in ~/.config/multiwan-dashboard/dashboard.log
#   ./wandash.sh stop       stop it
# Settings: DASH_PORT (8088), DASH_ALLOW (who may view), DASH_ADMIN (who may stop/rename),
#           DASH_HOME (settings folder), W30E_PASSWORD / DSL1_PASSWORD / DSL2_PASSWORD (skip the prompt).
cd "$(dirname "$0")" || exit 1
PY=$(command -v python3 || command -v python)
[ -n "$PY" ] || { echo "Python 3 is needed"; exit 1; }
HOME_DIR=${DASH_HOME:-${XDG_CONFIG_HOME:-$HOME/.config}/multiwan-dashboard}
PORT=${DASH_PORT:-8088}
case "$1" in
  stop)
    "$PY" - "$PORT" <<'EOF'
import sys, urllib.request
try:
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/api/stop", method="POST"), timeout=3)
    print("Multi-WAN dashboard stopped")
except Exception:
    print("Multi-WAN dashboard is not running")
EOF
    ;;
  start)
    mkdir -p "$HOME_DIR"
    nohup "$PY" collector.py >>"$HOME_DIR/dashboard.log" 2>&1 </dev/null &
    echo "Multi-WAN dashboard starting on port $PORT (log: $HOME_DIR/dashboard.log)"
    ;;
  *)
    exec "$PY" collector.py
    ;;
esac
