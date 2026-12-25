#!/bin/bash
# Starts all four programs. Press Ctrl+C to stop them all.
cd "$(dirname "$0")" || exit 1
trap 'kill 0' EXIT

(cd pretend_store && ../backend/.venv/bin/uvicorn main:app --reload --port 8001) &
(cd backend && .venv/bin/uvicorn main:app --reload --port 8000) &
(cd backend && .venv/bin/python worker.py) &
(cd frontend && npm run dev) &
wait
