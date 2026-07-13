"""
app/services/error_classifier.py — Transfer Error Classifier.

Maps exceptions raised during SFTP operations to one of two classes:

* ``ErrorClass.TRANSIENT`` — temporary condition; the transfer agent
  should retry after a back-off interval.
* ``ErrorClass.PERMANENT`` — unrecoverable condition; the transfer
  agent must abort immediately, mark the record FAILED, and alert the
  operator.

This module is intentionally standalone: it imports only from the
standard library and from ``paramiko``.  The sole reference to
``HostKeyMismatchError`` (which is defined in
``app.services.transfer_agent``) is resolved through a **lazy import**
inside the body of :func:`classify_error` so that importing
``error_classifier`` never triggers a circular dependency.
"""

from __future__ import annotations

import errno
import socket
from enum import Enum

import paramiko


# ---------------------------------------------------------------------------
# Error class enumeration
# ---------------------------------------------------------------------------


class ErrorClass(str, Enum):
    """Classification of a transfer error for retry-decision purposes."""

    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------


def classify_error(exc: Exception) -> ErrorClass:
    """
    Classify *exc* as either :attr:`ErrorClass.TRANSIENT` or
    :attr:`ErrorClass.PERMANENT`.

    Classification rules (evaluated top-to-bottom; first match wins):

    PERMANENT
    ---------
    * :class:`paramiko.AuthenticationException`
    * :class:`paramiko.BadHostKeyException`
    * ``HostKeyMismatchError`` (defined in
      ``app.services.transfer_agent``; resolved via lazy import)
    * :class:`IOError` / :class:`OSError` with ``errno.ENOENT``
      (remote path not found)
    * :class:`paramiko.SFTPError` whose first argument is ``2``
      (SSH_FX_NO_SUCH_FILE)

    TRANSIENT
    ---------
    * :class:`socket.timeout`
    * :class:`ConnectionResetError`
    * :class:`EOFError`
    * :class:`paramiko.SSHException` (the generic base class, not one
      of the permanent sub-classes listed above)
    * All other :class:`IOError` / :class:`OSError`

    Parameters
    ----------
    exc:
        The exception to classify.

    Returns
    -------
    ErrorClass
        ``PERMANENT`` or ``TRANSIENT``.
    """
    # ------------------------------------------------------------------
    # Permanent: authentication / identity failures
    # ------------------------------------------------------------------
    if isinstance(exc, paramiko.AuthenticationException):
        return ErrorClass.PERMANENT

    if isinstance(exc, paramiko.BadHostKeyException):
        return ErrorClass.PERMANENT

    # Lazy import to avoid circular dependency:
    # HostKeyMismatchError lives in transfer_agent which itself imports
    # this module.  By importing only inside this function call we break
    # the import cycle.
    try:
        from app.services.transfer_agent import HostKeyMismatchError  # noqa: PLC0415
        if isinstance(exc, HostKeyMismatchError):
            return ErrorClass.PERMANENT
    except ImportError:
        # transfer_agent not yet available (e.g. during isolated unit
        # tests that stub the exception).  Fall through to remaining
        # checks — a stray HostKeyMismatchError would never reach here
        # in production because it is always raised *by* transfer_agent.
        pass

    # ------------------------------------------------------------------
    # Permanent: SFTP "no such file" (SSH_FX_NO_SUCH_FILE = 2)
    # ------------------------------------------------------------------
    if isinstance(exc, paramiko.SFTPError):
        # SFTPError stores the SFTP error code as the first positional
        # argument when raised by paramiko's SFTP subsystem.
        if exc.args and exc.args[0] == 2:
            return ErrorClass.PERMANENT
        # Any other SFTPError falls through to the SSHException branch
        # below (SFTPError is a subclass of SSHException).

    # ------------------------------------------------------------------
    # Permanent: local / remote path not found (errno.ENOENT)
    # ------------------------------------------------------------------
    if isinstance(exc, IOError) and exc.errno == errno.ENOENT:
        return ErrorClass.PERMANENT

    # ------------------------------------------------------------------
    # Transient: explicit network-level conditions
    # ------------------------------------------------------------------
    if isinstance(exc, socket.timeout):
        return ErrorClass.TRANSIENT

    if isinstance(exc, ConnectionResetError):
        return ErrorClass.TRANSIENT

    if isinstance(exc, EOFError):
        return ErrorClass.TRANSIENT

    # ------------------------------------------------------------------
    # Transient: generic SSH / SFTP protocol errors not already handled
    # ------------------------------------------------------------------
    # Note: paramiko.AuthenticationException and paramiko.SFTPError are
    # both subclasses of paramiko.SSHException, so they must be checked
    # *before* this branch (which they are, above).
    if isinstance(exc, paramiko.SSHException):
        return ErrorClass.TRANSIENT

    # ------------------------------------------------------------------
    # Transient: all other I/O errors (non-ENOENT)
    # ------------------------------------------------------------------
    if isinstance(exc, IOError):
        return ErrorClass.TRANSIENT

    # ------------------------------------------------------------------
    # Default: treat anything unrecognised as transient so we don't
    # silently swallow potential retry opportunities.
    # ------------------------------------------------------------------
    return ErrorClass.TRANSIENT
