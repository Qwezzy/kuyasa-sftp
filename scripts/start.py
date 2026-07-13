#!/usr/bin/env python3
"""Start the Kuyasa SFTP API on http://127.0.0.1:8000."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

os.environ.setdefault("KUYASA_KEY_PASSPHRASE", "dev-change-me-passphrase")
os.environ.setdefault("KUYASA_API_SECRET", "dev-api-token")

import uvicorn  # noqa: E402

if __name__ == "__main__":
    token = os.environ["KUYASA_API_SECRET"]
    print()
    print("Dashboard:  http://127.0.0.1:8000")
    print("API docs:   http://127.0.0.1:8000/docs")
    print(f"API token:  {token}")
    print()
    print("Paste the API token into the dashboard home page.")
    print("Press Ctrl+C to stop.")
    print()
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)