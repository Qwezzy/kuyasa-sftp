"""
app/services/transfer_agent.py — SFTP Transfer Agent for the Kuyasa H2H service.

This module is responsible for all SFTP I/O.  The ``TransferAgent`` class is
stateless between calls; all state originates from ``H2HProfile`` and is
persisted back to the database after each operation.

``_open_sftp`` and ``_verify_fingerprint`` were implemented in task 6.1.
``run_push``, ``_upload_file``, and ``_size_check`` are added in task 6.3.
``run_pull`` and ``test_connection`` are added in tasks 6.6 and 6.9.

Requirements: 2.4, 2.5, 3.1, 3.2, 3.3, 3.4, 3.5, 9.5
"""

from __future__ import annotations

import hashlib
import logging
import os
import random
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import paramiko
import paramiko.client
from sqlalchemy.orm import Session

from app.models.models import (
    Direction,
    DownloadHistory,
    ErrorClass as ModelErrorClass,
    H2HProfile,
    TransferRecord,
    TransferStatus,
)
from app.services.error_classifier import ErrorClass as ClassifierErrorClass, classify_error
from app.services.freeze_engine import is_frozen, load_windows
from app.services.key_store import KeyStore
from app.services.notification_service import AlertEvent

if TYPE_CHECKING:  # Avoids circular imports; real classes arrive in later tasks.
    pass


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------


@dataclass
class TransferResult:
    """
    Outcome of a single :meth:`TransferAgent.run_push` or
    :meth:`TransferAgent.run_pull` invocation.

    Exactly one of the three flags will be ``True`` after a completed call.

    Attributes
    ----------
    success:
        The file was uploaded/downloaded, size-verified, and archived/staged.
    failed:
        The transfer completed but the size check failed (remote partial file
        was deleted and the record was queued for retry).
    suppressed:
        The transfer was not attempted because a freeze window is active.
    """

    success: bool = False
    failed: bool = False
    suppressed: bool = False


# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------


class HostKeyMismatchError(Exception):
    """
    Raised when the server's host key fingerprint does not match the
    fingerprint stored in the Key Store for the target H2H profile.

    Parameters
    ----------
    actual_fp:
        The MD5 fingerprint computed from the key presented by the server,
        formatted as colon-separated hex pairs (e.g. ``"ab:cd:ef:..."``).
    expected_fp:
        The fingerprint that was stored in the Key Store and that the server
        was expected to present.
    """

    def __init__(self, actual_fp: str, expected_fp: str) -> None:
        self.actual_fp: str = actual_fp
        self.expected_fp: str = expected_fp
        super().__init__(
            f"Host key mismatch — expected {expected_fp!r}, got {actual_fp!r}"
        )


# ---------------------------------------------------------------------------
# Transfer Agent
# ---------------------------------------------------------------------------


class TransferAgent:
    """
    Executes SFTP push and pull operations for a single H2H profile.

    The agent is **stateless between calls**.  All configuration is read from
    the ``H2HProfile`` (and associated ``KeyStoreEntry``) at the start of
    each operation, and results are written back to the database before the
    method returns.

    Parameters
    ----------
    db:
        SQLAlchemy session used for all database reads and writes.
    passphrase:
        Passphrase for the ``KeyStore`` Fernet key derivation.  Defaults to
        the value of ``KUYASA_KEY_PASSPHRASE`` environment variable (via
        ``app.config``).
    audit_logger:
        An ``AuditLogger`` instance injected by the caller.  Must expose
        ``log_event(profile_id, event_type, detail)``.  When *None* is
        supplied a fallback using the standard ``logging`` module is used.
    notification_service:
        A ``NotificationService`` instance injected by the caller.  Must
        expose ``send_alert(profile_id, event)``.  When *None* no
        notification is sent (suitable for early integration stages before
        the service is implemented).
    """

    def __init__(
        self,
        db: Session,
        passphrase: str | None = None,
        *,
        audit_logger: object | None = None,
        notification_service: object | None = None,
    ) -> None:
        self._db = db
        self._passphrase = passphrase
        self._audit_logger = audit_logger
        self._notification_service = notification_service

    # ------------------------------------------------------------------
    # Internal: SSH / SFTP helpers
    # ------------------------------------------------------------------

    def _compute_fingerprint(self, server_key: paramiko.PKey) -> str:
        """
        Compute the MD5 fingerprint of *server_key* in colon-separated
        lower-case hex format.

        Example return value::

            "67:8f:1b:c4:7e:f1:49:e1:8a:73:87:10:7e:95:03:3e"

        Parameters
        ----------
        server_key:
            The paramiko ``PKey`` instance returned by
            ``transport.get_remote_server_key()``.

        Returns
        -------
        str
            32 lower-case hex digits separated by colons (16 pairs).
        """
        raw_md5 = hashlib.md5(server_key.asbytes()).hexdigest()
        return ":".join(raw_md5[i : i + 2] for i in range(0, len(raw_md5), 2))

    def _verify_fingerprint(
        self,
        transport: paramiko.Transport,
        expected_md5: str,
        profile_id: str,
        client: paramiko.SSHClient,
    ) -> None:
        """
        Verify the remote server's host key fingerprint against *expected_md5*.

        If the fingerprints match, this method returns silently and the
        caller may proceed to open an SFTP channel.

        If they do **not** match:

        1. A ``HOST_KEY_MISMATCH`` event is written to the Audit Log.
        2. The ``NotificationService`` is invoked with the same event.
        3. *client* is closed so the underlying SSH transport is torn down.
        4. :exc:`HostKeyMismatchError` is raised.

        Parameters
        ----------
        transport:
            The live ``paramiko.Transport`` obtained from
            ``client.get_transport()`` after a successful ``connect()`` call.
        expected_md5:
            The fingerprint string stored in the Key Store, formatted as
            colon-separated hex pairs (e.g. ``"67:8f:1b:c4:..."``).
        profile_id:
            The UUID string of the H2H profile being connected.  Used to
            scope the audit log entry and notification.
        client:
            The ``paramiko.SSHClient`` whose transport we are verifying.
            Closed in-place if the fingerprint does not match.

        Raises
        ------
        HostKeyMismatchError
            If ``actual_fp != expected_md5``.
        """
        server_key = transport.get_remote_server_key()
        actual_fp = self._compute_fingerprint(server_key)

        if actual_fp == expected_md5:
            logger.debug(
                "Host key fingerprint verified for profile %s: %s",
                profile_id,
                actual_fp,
            )
            return

        # Mismatch — log, alert, close, raise.
        detail = (
            f"expected={expected_md5!r} actual={actual_fp!r} "
            f"profile_id={profile_id!r}"
        )
        logger.error("HOST_KEY_MISMATCH %s", detail)

        # 1. Audit log
        if self._audit_logger is not None:
            self._audit_logger.log_event(  # type: ignore[attr-defined]
                profile_id=profile_id,
                event_type="HOST_KEY_MISMATCH",
                detail=detail,
            )
        else:
            # Fallback: write directly to the database via ORM so the audit
            # entry is never silently dropped even before AuditLogger exists.
            from datetime import datetime, timezone

            from app.models.models import AuditLog

            entry = AuditLog(
                event_time=datetime.now(timezone.utc).replace(tzinfo=None),
                profile_id=profile_id,
                event_type="HOST_KEY_MISMATCH",
                outcome="FAILURE",
                error_message=detail,
            )
            self._db.add(entry)
            self._db.commit()

        # 2. Notification
        if self._notification_service is not None:
            self._notification_service.send_alert(  # type: ignore[attr-defined]
                profile_id=profile_id,
                event="HOST_KEY_MISMATCH",
            )
        else:
            logger.warning(
                "NotificationService not configured — skipping HOST_KEY_MISMATCH "
                "alert for profile %s",
                profile_id,
            )

        # 3. Close SSH client
        client.close()

        # 4. Raise
        raise HostKeyMismatchError(actual_fp, expected_md5)

    def _open_sftp(self, profile: H2HProfile) -> paramiko.SFTPClient:
        """
        Open an authenticated SFTP channel to the bank server described by
        *profile* and return the resulting ``paramiko.SFTPClient``.

        The method:

        1. Loads the SSH private key for *profile* from the ``KeyStore``.
        2. Retrieves the expected host fingerprint from the ``KeyStore``.
        3. Creates a ``paramiko.SSHClient`` with ``RejectPolicy`` (never
           auto-accept unknown host keys) and connects with
           ``look_for_keys=False`` and ``allow_agent=False``.
        4. Calls :meth:`_verify_fingerprint` — aborts if there is a mismatch.
        5. Opens and returns the SFTP channel.

        Parameters
        ----------
        profile:
            The ``H2HProfile`` instance describing the target bank server.

        Returns
        -------
        paramiko.SFTPClient
            An open SFTP channel.  The caller is responsible for closing it
            (and the underlying ``SSHClient``) when the transfer is complete.

        Raises
        ------
        HostKeyMismatchError
            If the server's host key fingerprint does not match the stored
            fingerprint.
        KeyNotFoundError
            If no key has been registered for this profile.
        paramiko.AuthenticationException
            If the SSH authentication fails.
        paramiko.SSHException
            For other SSH-layer failures.
        """
        # Step 1 & 2 — retrieve credentials from Key Store.
        key_store = KeyStore(self._db, self._passphrase)
        private_key: paramiko.PKey = key_store.load_private_key(profile.id)
        expected_fp: str = key_store.get_fingerprint(profile.id)

        # Step 3 — build SSHClient with strict host-key policy.
        client = paramiko.SSHClient()
        # RejectPolicy raises BadHostKeyException / NoValidConnectionsError
        # for any host key not already in the known-hosts set.  We bypass
        # the known-hosts mechanism entirely: paramiko will still call the
        # policy for the presented key (even if there is no known_hosts file),
        # but we perform our OWN fingerprint check immediately after connect.
        # Using RejectPolicy prevents auto-acceptance of unknown keys.
        client.set_missing_host_key_policy(paramiko.client.RejectPolicy())

        try:
            client.connect(
                hostname=profile.hostname,
                port=profile.port,
                username=profile.h2h_user_id,
                pkey=private_key,
                look_for_keys=False,
                allow_agent=False,
            )
        except Exception:
            client.close()
            raise

        # Step 4 — verify fingerprint before any data channel is opened.
        transport = client.get_transport()
        if transport is None:
            client.close()
            raise paramiko.SSHException(
                f"No transport available after connecting to "
                f"{profile.hostname}:{profile.port}"
            )

        # _verify_fingerprint closes the client and raises on mismatch.
        self._verify_fingerprint(transport, expected_fp, profile.id, client)

        # Step 5 — open SFTP channel.
        sftp: paramiko.SFTPClient = client.open_sftp()
        return sftp

    def _open_sftp_with_client(
        self, profile: H2HProfile
    ) -> tuple[paramiko.SFTPClient, paramiko.SSHClient]:
        """
        Open an authenticated SFTP channel and return both the
        ``SFTPClient`` *and* the underlying ``SSHClient``.

        This variant is used by callers that need independent control over
        the SFTP channel and the SSH transport — most notably
        :meth:`test_connection`, which must close both objects explicitly.

        The connection sequence is identical to :meth:`_open_sftp`.

        Parameters
        ----------
        profile:
            The ``H2HProfile`` instance describing the target bank server.

        Returns
        -------
        tuple[paramiko.SFTPClient, paramiko.SSHClient]
            ``(sftp, ssh_client)`` — both open.  The caller **must** close
            both when done.

        Raises
        ------
        HostKeyMismatchError
            If the server's host key fingerprint does not match.
        KeyNotFoundError
            If no key has been registered for this profile.
        paramiko.AuthenticationException
            If the SSH authentication fails.
        paramiko.SSHException
            For other SSH-layer failures.
        """
        key_store = KeyStore(self._db, self._passphrase)
        private_key: paramiko.PKey = key_store.load_private_key(profile.id)
        expected_fp: str = key_store.get_fingerprint(profile.id)

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.client.RejectPolicy())

        try:
            client.connect(
                hostname=profile.hostname,
                port=profile.port,
                username=profile.h2h_user_id,
                pkey=private_key,
                look_for_keys=False,
                allow_agent=False,
            )
        except Exception:
            client.close()
            raise

        transport = client.get_transport()
        if transport is None:
            client.close()
            raise paramiko.SSHException(
                f"No transport available after connecting to "
                f"{profile.hostname}:{profile.port}"
            )

        # Closes client and raises on mismatch.
        self._verify_fingerprint(transport, expected_fp, profile.id, client)

        sftp: paramiko.SFTPClient = client.open_sftp()
        return sftp, client

    # ------------------------------------------------------------------
    # Internal: file I/O helpers
    # ------------------------------------------------------------------

    def _upload_file(
        self,
        sftp: paramiko.SFTPClient,
        local_path: str,
        remote_path: str,
    ) -> None:
        """
        Upload *local_path* to *remote_path* over *sftp*.

        Parameters
        ----------
        sftp:
            An open :class:`paramiko.SFTPClient`.
        local_path:
            Absolute (or resolvable) path on the local filesystem.
        remote_path:
            Destination path on the remote SFTP server.
        """
        sftp.put(local_path, remote_path)

    def _size_check(
        self,
        sftp: paramiko.SFTPClient,
        remote_path: str,
        local_size: int,
    ) -> bool:
        """
        Compare the remote file size reported by the server against the
        expected local size.

        Parameters
        ----------
        sftp:
            An open :class:`paramiko.SFTPClient`.
        remote_path:
            Path of the file on the remote SFTP server.
        local_size:
            Expected size in bytes (as recorded in the
            :class:`~app.models.models.TransferRecord`).

        Returns
        -------
        bool
            ``True`` iff ``sftp.stat(remote_path).st_size == local_size``.
        """
        return sftp.stat(remote_path).st_size == local_size

    # ------------------------------------------------------------------
    # Public: push operation
    # ------------------------------------------------------------------

    def run_push(self, profile_id: str) -> "TransferResult":
        """
        Execute a full SFTP push cycle for the given profile.

        Steps
        -----
        1. Load the :class:`~app.models.models.H2HProfile` from the database.
        2. Check freeze windows — return :class:`TransferResult(suppressed=True)`
           immediately if frozen.
        3. Find a PENDING :class:`~app.models.models.TransferRecord`
           for this profile (raises ValueError if none exists).
        4. Transition the record to ``IN_PROGRESS``.
        5. Open an SFTP channel with :meth:`_open_sftp_with_client`.
        6. Upload the local file via :meth:`_upload_file`.
        7. Verify remote size via :meth:`_size_check`.

           - **Size matches**: archive the local file, set ``SUCCESS``,
             log ``TRANSFER_SUCCESS``, return
             :class:`TransferResult(success=True)`.
           - **Size mismatch**: remove the remote partial file, set
             ``RETRYING``, log ``TRANSFER_FAIL``, return
             :class:`TransferResult(failed=True)`.

        The SFTP channel and SSH client are **always** closed in a
        ``finally`` block, regardless of outcome.

        Parameters
        ----------
        profile_id:
            UUID string of the target H2H profile.

        Returns
        -------
        TransferResult

        Raises
        ------
        ValueError
            If no H2HProfile exists for *profile_id*, or if no PENDING
            TransferRecord is found for the profile.
        """
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        # 1. Load profile
        profile: H2HProfile | None = (
            self._db.query(H2HProfile)
            .filter(H2HProfile.id == profile_id)
            .first()
        )
        if profile is None:
            raise ValueError(f"H2HProfile not found: {profile_id!r}")

        # 2. Freeze check
        frozen, _ = is_frozen(datetime.now(timezone.utc), load_windows(self._db))
        if frozen:
            if self._audit_logger is not None:
                self._audit_logger.log_event(profile_id, "SUPPRESSED")  # type: ignore[attr-defined]
            else:
                logger.info(
                    "Transfer suppressed for profile %s (freeze window)", profile_id
                )
            return TransferResult(suppressed=True)

        # 3. Find a PENDING or RETRYING TransferRecord
        transfer: TransferRecord | None = (
            self._db.query(TransferRecord)
            .filter(
                TransferRecord.profile_id == profile_id,
                TransferRecord.status.in_(
                    [
                        TransferStatus.PENDING,
                        TransferStatus.RETRYING,
                        TransferStatus.IN_PROGRESS,
                    ]
                ),
                TransferRecord.direction == Direction.PUSH,
            )
            .first()
        )
        if transfer is None:
            raise ValueError(
                f"No PENDING/RETRYING PUSH TransferRecord found for profile {profile_id!r}"
            )

        # 4. Transition to IN_PROGRESS
        transfer.status = TransferStatus.IN_PROGRESS
        transfer.started_at = now
        self._db.commit()

        sftp: paramiko.SFTPClient | None = None
        ssh_client: paramiko.SSHClient | None = None

        try:
            # 5. Open SFTP
            sftp, ssh_client = self._open_sftp_with_client(profile)

            # 6. Upload
            self._upload_file(sftp, transfer.local_path, transfer.remote_path)

            # 7. Size check
            if self._size_check(sftp, transfer.remote_path, transfer.local_size_b):
                # Success path — archive local file
                os.makedirs(profile.archive_dir, exist_ok=True)
                archive_path = os.path.join(
                    profile.archive_dir, os.path.basename(transfer.local_path)
                )
                shutil.move(transfer.local_path, archive_path)

                transfer.status = TransferStatus.SUCCESS
                transfer.archive_path = archive_path
                transfer.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
                self._db.commit()

                if self._audit_logger is not None:
                    self._audit_logger.log_transfer(  # type: ignore[attr-defined]
                        profile_id=profile_id,
                        direction="PUSH",
                        filename=os.path.basename(transfer.local_path),
                        size=transfer.local_size_b,
                        outcome="SUCCESS",
                    )
                else:
                    logger.info(
                        "TRANSFER_SUCCESS profile=%s file=%s",
                        profile_id,
                        transfer.local_path,
                    )

                return TransferResult(success=True)

            else:
                # Size mismatch — clean up remote partial file
                sftp.remove(transfer.remote_path)

                transfer.status = TransferStatus.RETRYING
                transfer.attempt_count = (transfer.attempt_count or 0) + 1
                transfer.last_error = "size mismatch"
                self._db.commit()

                if self._audit_logger is not None:
                    self._audit_logger.log_transfer(  # type: ignore[attr-defined]
                        profile_id=profile_id,
                        direction="PUSH",
                        filename=os.path.basename(transfer.local_path),
                        size=transfer.local_size_b,
                        outcome="FAILURE",
                        error_msg="size mismatch",
                    )
                else:
                    logger.error(
                        "TRANSFER_FAIL profile=%s reason=size_mismatch",
                        profile_id,
                    )

                return TransferResult(failed=True)

        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass
            if ssh_client is not None:
                try:
                    ssh_client.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Internal: download helper
    # ------------------------------------------------------------------

    def _download_file(
        self,
        sftp: paramiko.SFTPClient,
        remote_path: str,
        local_path: str,
    ) -> None:
        """
        Download *remote_path* from *sftp* to *local_path*.

        Parameters
        ----------
        sftp:
            An open :class:`paramiko.SFTPClient`.
        remote_path:
            Source path on the remote SFTP server.
        local_path:
            Destination path on the local filesystem.
        """
        sftp.get(remote_path, local_path)

    # ------------------------------------------------------------------
    # Public: pull operation
    # ------------------------------------------------------------------

    def run_pull(self, profile_id: str) -> "TransferResult":
        """
        Execute a full SFTP pull cycle for the given profile.

        Steps
        -----
        1. Load the :class:`~app.models.models.H2HProfile` from the database.
        2. Check freeze windows — return :class:`TransferResult(suppressed=True)`
           immediately if frozen.
        3. Open an SFTP channel with :meth:`_open_sftp_with_client`.
        4. List remote files in ``profile.remote_pull_dir``.
        5. Query :class:`~app.models.models.DownloadHistory` to find already-
           downloaded filenames; compute the set of new files.
        6. For each new file:
           a. Stat the remote file to get its expected size.
           b. Ensure the local staging directory exists.
           c. Download the file via :meth:`_download_file`.
           d. Compare local and remote sizes.

           - **Size matches**: insert a :class:`DownloadHistory` row, commit,
             log ``TRANSFER_SUCCESS``.
           - **Size mismatch**: delete the local partial file, log
             ``TRANSFER_FAIL``.

        The SFTP channel and SSH client are **always** closed in a
        ``finally`` block, regardless of outcome.

        Parameters
        ----------
        profile_id:
            UUID string of the target H2H profile.

        Returns
        -------
        TransferResult
            ``success=True`` if all new files were downloaded and verified.
            ``failed=True`` if at least one size check failed.
            ``suppressed=True`` if a freeze window was active.

        Raises
        ------
        ValueError
            If no :class:`~app.models.models.H2HProfile` exists for
            *profile_id*.
        """
        # 1. Load profile
        profile: H2HProfile | None = (
            self._db.query(H2HProfile)
            .filter(H2HProfile.id == profile_id)
            .first()
        )
        if profile is None:
            raise ValueError(f"H2HProfile not found: {profile_id!r}")

        # 2. Freeze check
        frozen, _ = is_frozen(datetime.now(), load_windows(self._db))
        if frozen:
            if self._audit_logger is not None:
                self._audit_logger.log_event(profile_id, "SUPPRESSED")
            else:
                logger.info(
                    "Pull suppressed for profile %s (freeze window)", profile_id
                )
            return TransferResult(suppressed=True)

        sftp: paramiko.SFTPClient | None = None
        ssh_client: paramiko.SSHClient | None = None
        any_failed = False

        try:
            # 3. Open SFTP
            sftp, ssh_client = self._open_sftp_with_client(profile)

            # 4. List remote files
            remote_files: list[str] = sftp.listdir(profile.remote_pull_dir)

            # 5. Deduplicate against DownloadHistory
            already: set[str] = {
                r.filename
                for r in self._db.query(DownloadHistory)
                .filter(DownloadHistory.profile_id == profile_id)
                .all()
            }
            new_files = [f for f in remote_files if f not in already]

            # 6. Download each new file
            for filename in new_files:
                remote_path = (
                    profile.remote_pull_dir.rstrip("/") + "/" + filename
                )

                # a. Stat for expected size
                remote_size: int = sftp.stat(remote_path).st_size

                # b. Ensure staging dir exists
                os.makedirs(profile.staging_dir, exist_ok=True)

                # c. Download
                local_path = os.path.join(profile.staging_dir, filename)
                self._download_file(sftp, remote_path, local_path)

                # d. Size check
                local_size = os.path.getsize(local_path)
                if local_size == remote_size:
                    # Success — record in DownloadHistory
                    now = datetime.now(timezone.utc).replace(tzinfo=None)
                    history = DownloadHistory(
                        id=str(uuid.uuid4()),
                        profile_id=profile_id,
                        filename=filename,
                        downloaded_at=now,
                        local_path=local_path,
                    )
                    self._db.add(history)
                    self._db.commit()

                    if self._audit_logger is not None:
                        self._audit_logger.log_transfer(
                            profile_id=profile_id,
                            direction="PULL",
                            filename=filename,
                            size=local_size,
                            outcome="SUCCESS",
                        )
                    else:
                        logger.info(
                            "TRANSFER_SUCCESS profile=%s file=%s",
                            profile_id,
                            filename,
                        )

                else:
                    # Size mismatch — remove partial local file
                    os.remove(local_path)
                    any_failed = True

                    if self._audit_logger is not None:
                        self._audit_logger.log_transfer(
                            profile_id=profile_id,
                            direction="PULL",
                            filename=filename,
                            size=remote_size,
                            outcome="FAILURE",
                            error_msg="size mismatch",
                        )
                    else:
                        logger.error(
                            "TRANSFER_FAIL profile=%s file=%s reason=size_mismatch",
                            profile_id,
                            filename,
                        )

        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass
            if ssh_client is not None:
                try:
                    ssh_client.close()
                except Exception:
                    pass

        if any_failed:
            return TransferResult(failed=True)
        return TransferResult(success=True)

    # ------------------------------------------------------------------
    # Retry loop, requeue
    # ------------------------------------------------------------------

    def _backoff_seconds(self, profile: H2HProfile, attempt: int) -> float:
        """Exponential back-off with jitter, capped at 300 s."""
        return min(
            profile.retry_backoff_s * (2 ** (attempt - 1)) + random.uniform(0, 1),
            300,
        )

    @staticmethod
    def _to_model_error_class(
        error_class: ClassifierErrorClass,
    ) -> ModelErrorClass:
        return (
            ModelErrorClass.TRANSIENT
            if error_class == ClassifierErrorClass.TRANSIENT
            else ModelErrorClass.PERMANENT
        )

    def _notify_max_retries(
        self,
        profile_id: str,
        transfer_id: str | None = None,
    ) -> None:
        if self._notification_service is not None:
            self._notification_service.send_alert(  # type: ignore[attr-defined]
                profile_id=profile_id,
                event=AlertEvent.TRANSFER_MAX_RETRIES_EXCEEDED,
                transfer_id=transfer_id,
            )

    def _finalize_transfer_failure(
        self,
        transfer: TransferRecord,
        profile_id: str,
        error_msg: str,
        error_class: ClassifierErrorClass,
    ) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        transfer.status = TransferStatus.FAILED
        transfer.last_error = error_msg
        transfer.error_class = self._to_model_error_class(error_class)
        transfer.completed_at = now
        self._db.commit()

        if self._audit_logger is not None:
            self._audit_logger.log_transfer(  # type: ignore[attr-defined]
                profile_id=profile_id,
                direction=transfer.direction.value,
                filename=transfer.filename,
                size=transfer.local_size_b,
                outcome="FAILURE",
                error_msg=error_msg,
            )

        self._notify_max_retries(profile_id, transfer.id)

    def run_push_with_retry(self, profile_id: str) -> TransferResult:
        """
        Execute :meth:`run_push` with exponential back-off on transient failures.

        Permanent errors and max-retry exhaustion mark the transfer FAILED
        and alert the operator.
        """
        profile: H2HProfile | None = (
            self._db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
        )
        if profile is None:
            raise ValueError(f"H2HProfile not found: {profile_id!r}")

        frozen, _ = is_frozen(datetime.now(timezone.utc), load_windows(self._db))
        if frozen:
            if self._audit_logger is not None:
                self._audit_logger.log_event(profile_id, "SUPPRESSED")  # type: ignore[attr-defined]
            return TransferResult(suppressed=True)

        while True:
            transfer: TransferRecord | None = (
                self._db.query(TransferRecord)
                .filter(
                    TransferRecord.profile_id == profile_id,
                    TransferRecord.status.in_(
                        [
                            TransferStatus.PENDING,
                            TransferStatus.RETRYING,
                            TransferStatus.IN_PROGRESS,
                        ]
                    ),
                    TransferRecord.direction == Direction.PUSH,
                )
                .first()
            )
            if transfer is None:
                raise ValueError(
                    f"No active PUSH TransferRecord found for profile {profile_id!r}"
                )

            try:
                result = self.run_push(profile_id)
                if result.suppressed or result.success:
                    return result

                self._db.refresh(transfer)
                if transfer.attempt_count >= profile.max_retries:
                    self._finalize_transfer_failure(
                        transfer,
                        profile_id,
                        transfer.last_error or "size mismatch",
                        ClassifierErrorClass.TRANSIENT,
                    )
                    return TransferResult(failed=True)

                transfer.status = TransferStatus.RETRYING
                self._db.commit()
                time.sleep(self._backoff_seconds(profile, transfer.attempt_count))

            except Exception as exc:
                transfer.status = TransferStatus.RETRYING
                self._db.refresh(transfer)
                error_class = classify_error(exc)
                transfer.attempt_count = (transfer.attempt_count or 0) + 1
                transfer.last_error = str(exc)
                transfer.error_class = self._to_model_error_class(error_class)
                self._db.commit()

                if (
                    error_class == ClassifierErrorClass.PERMANENT
                    or transfer.attempt_count >= profile.max_retries
                ):
                    self._finalize_transfer_failure(
                        transfer, profile_id, str(exc), error_class
                    )
                    if error_class == ClassifierErrorClass.PERMANENT:
                        raise
                    return TransferResult(failed=True)

                transfer.status = TransferStatus.RETRYING
                self._db.commit()
                time.sleep(self._backoff_seconds(profile, transfer.attempt_count))

    def run_pull_with_retry(self, profile_id: str) -> TransferResult:
        """Execute :meth:`run_pull` with back-off on transient connection errors."""
        profile: H2HProfile | None = (
            self._db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
        )
        if profile is None:
            raise ValueError(f"H2HProfile not found: {profile_id!r}")

        frozen, _ = is_frozen(datetime.now(timezone.utc), load_windows(self._db))
        if frozen:
            if self._audit_logger is not None:
                self._audit_logger.log_event(profile_id, "SUPPRESSED")  # type: ignore[attr-defined]
            return TransferResult(suppressed=True)

        attempt = 0
        while attempt < profile.max_retries:
            attempt += 1
            try:
                result = self.run_pull(profile_id)
                if result.suppressed:
                    return result
                if result.success:
                    return result
                if result.failed and attempt >= profile.max_retries:
                    self._notify_max_retries(profile_id)
                    return result
                if result.failed:
                    time.sleep(self._backoff_seconds(profile, attempt))
                    continue
                return result
            except Exception as exc:
                error_class = classify_error(exc)
                if (
                    error_class == ClassifierErrorClass.PERMANENT
                    or attempt >= profile.max_retries
                ):
                    self._notify_max_retries(profile_id)
                    if self._audit_logger is not None:
                        self._audit_logger.log_transfer(  # type: ignore[attr-defined]
                            profile_id=profile_id,
                            direction="PULL",
                            filename=None,
                            size=None,
                            outcome="FAILURE",
                            error_msg=str(exc),
                        )
                    if error_class == ClassifierErrorClass.PERMANENT:
                        raise
                    return TransferResult(failed=True)
                time.sleep(self._backoff_seconds(profile, attempt))

        self._notify_max_retries(profile_id)
        return TransferResult(failed=True)

    def requeue(self, transfer_id: str) -> TransferRecord:
        """
        Reset a failed transfer so it can be retried manually.

        Sets ``status=PENDING``, ``attempt_count=0``, and clears error fields.
        """
        transfer: TransferRecord | None = (
            self._db.query(TransferRecord)
            .filter(TransferRecord.id == transfer_id)
            .first()
        )
        if transfer is None:
            raise ValueError(f"TransferRecord not found: {transfer_id!r}")

        transfer.status = TransferStatus.PENDING
        transfer.attempt_count = 0
        transfer.last_error = None
        transfer.error_class = None
        transfer.started_at = None
        transfer.completed_at = None
        self._db.commit()
        return transfer


# ---------------------------------------------------------------------------
# Connection test result dataclass
# ---------------------------------------------------------------------------


@dataclass
class ConnectionTestResult:
    """
    Result of a :meth:`TransferAgent.test_connection` call.

    Attributes
    ----------
    success:
        ``True`` if the connection was established, the host fingerprint was
        verified, and the SFTP channel responded correctly.  ``False`` on any
        error.
    latency_ms:
        Round-trip time in milliseconds from the start of the call until
        either the successful ``listdir("/")`` response or the point of
        failure.
    fingerprint_matched:
        ``True`` if the server presented a host key that matched the stored
        fingerprint.  ``False`` on a host key mismatch or if the connection
        did not reach the fingerprint verification stage.
    error:
        Human-readable error description; ``None`` when *success* is ``True``.
    """

    success: bool
    latency_ms: float
    fingerprint_matched: bool
    error: str | None = None


# ---------------------------------------------------------------------------
# test_connection (appended to TransferAgent below via module-level patch)
# ---------------------------------------------------------------------------

# The method is added directly to the TransferAgent class body above the
# closing of the file so that it is a proper instance method.  We append it
# here after the dataclass definition so that ``ConnectionTestResult`` is
# already in scope when the method body is parsed.


def _test_connection(self: TransferAgent, profile_id: str) -> ConnectionTestResult:
    """
    Perform a lightweight connection smoke-test for *profile_id*.

    The method connects to the bank SFTP server, verifies the host key
    fingerprint, calls ``sftp.listdir("/")`` to confirm the channel is
    functional, then closes both the SFTP channel and the SSH transport.
    **No file data is transferred.**

    A ``CONNECTION_TEST`` event is written to the Audit Log regardless of
    outcome (success or failure).

    Parameters
    ----------
    profile_id:
        UUID string of the :class:`~app.models.models.H2HProfile` to test.

    Returns
    -------
    ConnectionTestResult
        Always returned (never raises to the caller).  Inspect
        ``result.success`` and ``result.error`` for outcome details.
    """
    start = time.monotonic()

    profile = (
        self._db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
    )
    if profile is None:
        latency_ms = (time.monotonic() - start) * 1000
        error_msg = f"Profile not found: {profile_id!r}"
        logger.error("test_connection: %s", error_msg)
        if self._audit_logger is not None:
            self._audit_logger.log_event(  # type: ignore[attr-defined]
                profile_id=profile_id,
                event_type="CONNECTION_TEST",
                detail=error_msg,
            )
        return ConnectionTestResult(
            success=False,
            latency_ms=latency_ms,
            fingerprint_matched=False,
            error=error_msg,
        )

    try:
        sftp, ssh_client = self._open_sftp_with_client(profile)
        try:
            sftp.listdir("/")
        finally:
            sftp.close()
            ssh_client.close()

        latency_ms = (time.monotonic() - start) * 1000
        logger.info(
            "test_connection: profile %s connected successfully in %.1f ms",
            profile_id,
            latency_ms,
        )
        if self._audit_logger is not None:
            self._audit_logger.log_event(  # type: ignore[attr-defined]
                profile_id=profile_id,
                event_type="CONNECTION_TEST",
                detail=f"success latency_ms={latency_ms:.1f}",
            )
        return ConnectionTestResult(
            success=True,
            latency_ms=latency_ms,
            fingerprint_matched=True,
        )

    except HostKeyMismatchError as exc:
        latency_ms = (time.monotonic() - start) * 1000
        error_msg = str(exc)
        logger.error(
            "test_connection: host key mismatch for profile %s: %s",
            profile_id,
            error_msg,
        )
        if self._audit_logger is not None:
            self._audit_logger.log_event(  # type: ignore[attr-defined]
                profile_id=profile_id,
                event_type="CONNECTION_TEST",
                detail=f"HOST_KEY_MISMATCH error={error_msg}",
            )
        return ConnectionTestResult(
            success=False,
            latency_ms=latency_ms,
            fingerprint_matched=False,
            error=error_msg,
        )

    except Exception as exc:
        latency_ms = (time.monotonic() - start) * 1000
        error_msg = str(exc)
        logger.error(
            "test_connection: connection failed for profile %s: %s",
            profile_id,
            error_msg,
        )
        if self._audit_logger is not None:
            self._audit_logger.log_event(  # type: ignore[attr-defined]
                profile_id=profile_id,
                event_type="CONNECTION_TEST",
                detail=f"error={error_msg}",
            )
        return ConnectionTestResult(
            success=False,
            latency_ms=latency_ms,
            fingerprint_matched=False,
            error=error_msg,
        )


# Attach as a proper bound method on TransferAgent.
TransferAgent.test_connection = _test_connection  # type: ignore[attr-defined]
