"""Smoke test: TransferAgent uses SFTP only, never FTP."""

from __future__ import annotations

import ast
from pathlib import Path


def test_transfer_agent_has_no_ftp_imports():
    source = Path("app/services/transfer_agent.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)

    for name in imports:
        assert "ftplib" not in name.lower()
        assert name != "ftp"


def test_transfer_agent_uses_paramiko_sftp():
    source = Path("app/services/transfer_agent.py").read_text(encoding="utf-8")
    assert "paramiko.SFTPClient" in source or "open_sftp" in source
    assert "sftp.put" in source or "_upload_file" in source