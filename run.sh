#!/usr/bin/env bash
# AnsiPatch launcher (Linux).
#   ./run.sh setup            create .venv and install requirements
#   ./run.sh                  start the web UI (same as: ./run.sh serve)
#   ./run.sh test             install requirements-dev.txt (every time: needs network/proxy), run pytest
#   ./run.sh reset-password   new admin password in data/initial-password.txt, all sessions logged out
# Environment: ANSIPATCH_HOST (0.0.0.0), ANSIPATCH_PORT (8080), ANSIPATCH_DATA_DIR (data/ next to app/),
#              ANSIPATCH_VENV (.venv). Behind a proxy export HTTPS_PROXY/HTTP_PROXY before "setup" and "test".
# "serve" listens on all addresses (plain HTTP): fine for development. A real installation runs
# deploy/ansipatch.service (127.0.0.1 behind nginx TLS) - docs/DEPLOY.md.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

VENV="${ANSIPATCH_VENV:-.venv}"
HOST="${ANSIPATCH_HOST:-0.0.0.0}"
PORT="${ANSIPATCH_PORT:-8080}"

need_venv() {
  if [ ! -x "$VENV/bin/python" ]; then
    echo "No virtualenv at $VENV - run: ./run.sh setup" >&2
    exit 1
  fi
}

case "${1:-serve}" in
  setup)
    python3 -m venv "$VENV"
    "$VENV/bin/pip" install --upgrade pip
    "$VENV/bin/pip" install -r requirements.txt
    echo "Done. Start with: ./run.sh"
    ;;
  serve)
    need_venv
    PATH="$(cd "$VENV/bin" && pwd):$PATH"  # ansible-playbook from the venv
    export PATH
    # One worker only: the job queue and scheduler live in-process.
    exec "$VENV/bin/uvicorn" app.main:app --host "$HOST" --port "$PORT" --workers 1
    ;;
  test)
    need_venv
    "$VENV/bin/pip" install -q -r requirements-dev.txt
    exec "$VENV/bin/python" -m pytest
    ;;
  reset-password)
    need_venv
    exec "$VENV/bin/python" -m app.main reset-password
    ;;
  *)
    echo "usage: $0 [setup|serve|test|reset-password]" >&2
    exit 2
    ;;
esac
