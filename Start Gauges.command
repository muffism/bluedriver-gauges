#!/bin/zsh
cd "${0:A:h}" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up (needs internet once)..."
  python3 -m venv .venv && .venv/bin/python -m pip install -q bleak || { rm -rf .venv; echo "Setup failed. Install Python 3.10 or later from python.org."; exit 1; }
fi
exec caffeinate -is .venv/bin/python gauges.py "$@"
