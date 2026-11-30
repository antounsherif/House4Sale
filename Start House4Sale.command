#!/bin/bash
# Double-click to start House4Sale. Close this window (or press Ctrl+C) to stop it.
cd "$(dirname "$0")"
if curl -s -o /dev/null localhost:8765; then
  open http://localhost:8765
else
  python3 app.py
fi
