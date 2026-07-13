"""
tests/unit/test_error_classifier.py

Unit tests for app.services.error_classifier.classify_error.

Covers every row in the design's Error Classification table plus a
handful of edge / boundary cases (e.g. SFTPError with non-2 code,
IOError without errno, completely unknown exceptions).
"""

from __future__ import annotations

import errno
import socket
from unittest.mock import MagicMock

import paramiko
import pytest

from app.services.error_classifier import ErrorClass, classify_error


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ioerror(err_no: int | None) -> IOError:
    """Build an IOError with an optional errno value."""
    exc = IOError("test io error")
    exc.errno = err_no
    return exc


# ---------------------------------------------------------------------------
# PERMANENT cases
# ---------------------------------------------------------------------------


class TestPermanentErrors:
    def test_authentication_exception_is_permanent(self):
        exc = paramiko.AuthenticationException("bad credentials")
        assert classify_error(exc) == ErrorClass.PERMANENT

    def test_bad_host_key_exception_is_permanent(self):
        # paramiko.BadHostKeyException requires hostname + got + expected keys
        hostname = "sftp.example.com"
        got_key = MagicMock(spec=paramiko.RSAKey)
        got_key.get_name.return_value = "ssh-rsa"
        got_key.asbytes.return_value = b"\x00" * 16
        expected_key = MagicMock(spec=paramiko.RSAKey)
        expected_key.get_name.return_value = "ssh-rsa"
        expected_key.asbytes.return_value = b"\xff" * 16
        exc = paramiko.BadHostKeyException(hostname, got_key, expected_key)
        assert classify_error(exc) == ErrorClass.PERMANENT

    def test_sftp_error_code_2_is_permanent(self):
        """SSH_FX_NO_SUCH_FILE (code 2) → PERMANENT."""
        exc = paramiko.SFTPError(2, "no such file")
        assert classify_error(exc) == ErrorClass.PERMANENT

    def test_ioerror_enoent_is_permanent(self):
        exc = _ioerror(errno.ENOENT)
        assert classify_error(exc) == ErrorClass.PERMANENT

    def test_oserror_enoent_is_permanent(self):
        """OSError is an alias for IOError in Python 3."""
        exc = OSError(errno.ENOENT, "No such file or directory", "/remote/path")
        assert classify_error(exc) == ErrorClass.PERMANENT


# ---------------------------------------------------------------------------
# TRANSIENT cases
# ---------------------------------------------------------------------------


class TestTransientErrors:
    def test_socket_timeout_is_transient(self):
        assert classify_error(socket.timeout("timed out")) == ErrorClass.TRANSIENT

    def test_connection_reset_error_is_transient(self):
        assert classify_error(ConnectionResetError("reset")) == ErrorClass.TRANSIENT

    def test_eof_error_is_transient(self):
        assert classify_error(EOFError("unexpected EOF")) == ErrorClass.TRANSIENT

    def test_generic_ssh_exception_is_transient(self):
        """A plain SSHException (not a permanent sub-class) is TRANSIENT."""
        exc = paramiko.SSHException("channel closed")
        assert classify_error(exc) == ErrorClass.TRANSIENT

    def test_ioerror_eperm_is_transient(self):
        """Non-ENOENT IOError should be TRANSIENT."""
        exc = _ioerror(errno.EPERM)
        assert classify_error(exc) == ErrorClass.TRANSIENT

    def test_ioerror_no_errno_is_transient(self):
        """IOError with no errno set (None) should be TRANSIENT."""
        exc = _ioerror(None)
        assert classify_error(exc) == ErrorClass.TRANSIENT

    def test_ioerror_econnreset_is_transient(self):
        exc = _ioerror(errno.ECONNRESET)
        assert classify_error(exc) == ErrorClass.TRANSIENT

    def test_sftp_error_non_2_code_is_transient(self):
        """SFTPError with code != 2 falls through to SSHException → TRANSIENT."""
        exc = paramiko.SFTPError(4, "failure")  # SSH_FX_FAILURE
        assert classify_error(exc) == ErrorClass.TRANSIENT

    def test_unknown_exception_defaults_to_transient(self):
        """Any unrecognised exception type gets the safe default: TRANSIENT."""
        assert classify_error(ValueError("unexpected")) == ErrorClass.TRANSIENT

    def test_runtime_error_defaults_to_transient(self):
        assert classify_error(RuntimeError("something broke")) == ErrorClass.TRANSIENT


# ---------------------------------------------------------------------------
# Boundary / ordering tests
# ---------------------------------------------------------------------------


class TestClassificationOrdering:
    def test_authentication_exception_checked_before_ssh_exception(self):
        """AuthenticationException is a subclass of SSHException; must → PERMANENT."""
        exc = paramiko.AuthenticationException()
        # If the SSHException branch fired first this would be TRANSIENT.
        assert classify_error(exc) == ErrorClass.PERMANENT

    def test_sftp_error_code_2_checked_before_ssh_exception(self):
        """SFTPError is a subclass of SSHException; code-2 variant must → PERMANENT."""
        exc = paramiko.SFTPError(2, "no such file")
        assert classify_error(exc) == ErrorClass.PERMANENT

    def test_enoent_checked_before_generic_ioerror(self):
        """ENOENT IOError must → PERMANENT even though 'all other IOError' → TRANSIENT."""
        exc = _ioerror(errno.ENOENT)
        assert classify_error(exc) == ErrorClass.PERMANENT

    def test_connection_reset_is_not_classified_as_ioerror(self):
        """ConnectionResetError is a subclass of OSError but should hit the
        explicit TRANSIENT branch, not the generic IOError branch."""
        exc = ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")
        assert classify_error(exc) == ErrorClass.TRANSIENT


# ---------------------------------------------------------------------------
# HostKeyMismatchError stub test
# (transfer_agent.py not yet implemented; verify graceful fallback path)
# ---------------------------------------------------------------------------


class TestHostKeyMismatchFallback:
    def test_stub_host_key_mismatch_error_still_classified(self, monkeypatch):
        """
        Simulate the situation where transfer_agent defines HostKeyMismatchError.
        Patch the lazy import path so we can test without the real module.
        """
        # Create a minimal stub exception class
        class HostKeyMismatchError(Exception):
            pass

        # Patch the lazy import inside classify_error by injecting a fake
        # transfer_agent module into sys.modules
        import sys
        fake_module = MagicMock()
        fake_module.HostKeyMismatchError = HostKeyMismatchError
        monkeypatch.setitem(sys.modules, "app.services.transfer_agent", fake_module)

        exc = HostKeyMismatchError("fp mismatch")
        assert classify_error(exc) == ErrorClass.PERMANENT
