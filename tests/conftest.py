"""Root pytest configuration and shared environment setup."""

from __future__ import annotations

import os

# Ensure mandatory config is present before any app module imports config.py.
os.environ.setdefault("KUYASA_KEY_PASSPHRASE", "test-passphrase-for-dev")
os.environ.setdefault("KUYASA_API_SECRET", "test-api-secret")