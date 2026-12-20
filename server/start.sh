#!/bin/sh
# Starts the journal at http://localhost:8765. Works on Mac and WSL.
cd "$(dirname "$0")" || exit 1
if ! .venv/bin/python -c "import pymysql" 2>/dev/null; then
  echo "Setting up (first run only)..."
  python3 -m venv .venv && .venv/bin/python -m pip install --quiet --disable-pip-version-check PyMySQL || exit 1
fi
exec .venv/bin/python server.py
