"""
app/services/key_store.py — Fernet-encrypted SSH private key storage.

The KeyStore class handles:
- Deriving a Fernet master key from a passphrase via PBKDF2-HMAC-SHA256
  (480,000 iterations, 16-byte salt persisted in key_material/salt.bin at mode 0600)
- Storing SSH private keys encrypted at rest in the KeyStoreEntry table
- Loading, decrypting, and returning paramiko PKey objects (never writes plaintext to disk)
- Managing host fingerprints per profile
- Exporting OpenSSH public keys

The passphrase and the derived Fernet key are NEVER logged or written to disk.
"""

from __future__ import annotations

import base64
import io
import logging
import os
import stat
import uuid
from pathlib import Path

import paramiko
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec as asym_ec
from cryptography.hazmat.primitives.asymmetric import ed25519 as asym_ed
from cryptography.hazmat.primitives.asymmetric import rsa as asym_rsa
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    load_pem_private_key,
    load_ssh_private_key,
)
from sqlalchemy.orm import Session

from app.models.models import KeyStoreEntry

logger = logging.getLogger(__name__)

# Salt file location (relative to the working directory unless overridden).
_DEFAULT_SALT_PATH = Path("key_material") / "salt.bin"
_SALT_SIZE = 16  # bytes
_PBKDF2_ITERATIONS = 480_000
_KEY_LENGTH = 32  # bytes → 256-bit Fernet key


class KeyStoreError(Exception):
    """Raised when a KeyStore operation fails."""


class KeyNotFoundError(KeyStoreError):
    """Raised when no KeyStoreEntry exists for the given profile_id."""


class KeyStore:
    """
    Manages Fernet-encrypted SSH private keys stored in the database.

    Parameters
    ----------
    db:
        SQLAlchemy session used for all database operations.
    passphrase:
        The operator-supplied passphrase used to derive the Fernet key.
        If *None*, the value is read from ``app.config.KUYASA_KEY_PASSPHRASE``.
    salt_path:
        Optional override for the salt file path (useful in tests).
    """

    def __init__(
        self,
        db: Session,
        passphrase: str | None = None,
        *,
        salt_path: Path | None = None,
    ) -> None:
        self._db = db

        # Resolve passphrase — import config lazily to avoid import-time side effects
        # in tests that set the env var after module load.
        if passphrase is None:
            from app.config import KUYASA_KEY_PASSPHRASE  # noqa: PLC0415

            passphrase = KUYASA_KEY_PASSPHRASE

        self._salt_path: Path = salt_path or _DEFAULT_SALT_PATH

        # Derive (but never store) the Fernet instance.
        salt = self._load_or_generate_salt()
        self._fernet: Fernet = self._derive_fernet(passphrase, salt)

        # Scrub passphrase from local scope as soon as derivation is done.
        del passphrase

    # ------------------------------------------------------------------
    # Salt management
    # ------------------------------------------------------------------

    def _load_or_generate_salt(self) -> bytes:
        """Return the persisted salt, generating and saving it if absent."""
        if self._salt_path.exists():
            return self._salt_path.read_bytes()

        # Generate a fresh random salt and persist it with restricted permissions.
        salt = os.urandom(_SALT_SIZE)
        self._salt_path.parent.mkdir(parents=True, exist_ok=True)
        self._salt_path.write_bytes(salt)

        # Restrict to owner read/write only (mode 0600) on Unix.
        # On Windows, Path.chmod is a no-op for most permission bits but we
        # attempt it anyway so the intent is recorded.
        try:
            self._salt_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except NotImplementedError:
            pass  # Windows may not support this; acceptable.

        return salt

    # ------------------------------------------------------------------
    # Key derivation
    # ------------------------------------------------------------------

    @staticmethod
    def _derive_fernet(passphrase: str, salt: bytes) -> Fernet:
        """
        Derive a Fernet instance from *passphrase* and *salt*.

        Uses PBKDF2-HMAC-SHA256 with 480,000 iterations producing a 32-byte key
        that is then base64url-encoded as required by Fernet.
        """
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=_KEY_LENGTH,
            salt=salt,
            iterations=_PBKDF2_ITERATIONS,
        )
        raw_key = kdf.derive(passphrase.encode())
        fernet_key = base64.urlsafe_b64encode(raw_key)
        return Fernet(fernet_key)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def store_private_key(
        self,
        profile_id: str,
        pem_bytes: bytes,
        passphrase: str | None = None,
    ) -> None:
        """
        Parse, re-serialise (without passphrase), encrypt, and persist a private key.

        Parameters
        ----------
        profile_id:
            The H2HProfile UUID string this key belongs to.
        pem_bytes:
            Raw PEM or OpenSSH private key bytes (may be passphrase-protected).
        passphrase:
            Passphrase protecting *pem_bytes*, or *None* if unprotected.
        """
        # Parse key using paramiko — supports RSA, Ed25519, ECDSA.
        # In paramiko 5.x, PKey.from_private_key() called on the base PKey
        # class does not work because PKey.__init__ doesn't accept file_obj.
        # We therefore detect the concrete key type via the cryptography library
        # (matching what paramiko.PKey.from_path does internally), then call
        # from_private_key on the appropriate subclass.
        try:
            key = _parse_private_key(pem_bytes, passphrase)
        except (paramiko.SSHException, ValueError) as exc:
            raise KeyStoreError(f"Failed to parse private key: {exc}") from exc

        # Re-serialise to unencrypted PEM bytes in memory (never touch disk).
        # paramiko 5.x uses a nacl backend for Ed25519 that lacks write_private_key
        # support, so we delegate to _pem_bytes_from_pkey() which handles all types.
        plain_pem_bytes = _pem_bytes_from_pkey(key)

        # Encrypt the plaintext PEM.
        encrypted_blob = self._encrypt(plain_pem_bytes)

        # Derive OpenSSH public key string.
        public_key_openssh = f"{key.get_name()} {key.get_base64()}"

        # Map paramiko key name → algorithm label.
        algorithm = _key_algorithm(key)

        # Upsert: update existing row for this profile, or insert a new one.
        existing = (
            self._db.query(KeyStoreEntry)
            .filter(KeyStoreEntry.profile_id == profile_id)
            .first()
        )
        if existing is not None:
            existing.encrypted_key_blob = encrypted_blob
            existing.key_algorithm = algorithm
            existing.public_key_openssh = public_key_openssh
            # Leave host_fingerprint unchanged on key rotation.
        else:
            entry = KeyStoreEntry(
                id=str(uuid.uuid4()),
                profile_id=profile_id,
                encrypted_key_blob=encrypted_blob,
                key_algorithm=algorithm,
                host_fingerprint="",  # Set later via store_fingerprint()
                public_key_openssh=public_key_openssh,
            )
            self._db.add(entry)

        self._db.commit()

    def load_private_key(self, profile_id: str) -> paramiko.PKey:
        """
        Decrypt and return the paramiko PKey for *profile_id*.

        The decrypted bytes exist only in RAM; they are never written to disk.

        Raises
        ------
        KeyNotFoundError
            If no key has been registered for *profile_id*.
        """
        entry = self._get_entry(profile_id)
        plain_bytes = self._decrypt(entry.encrypted_key_blob)
        try:
            return _parse_private_key(plain_bytes, None)
        except (paramiko.SSHException, ValueError) as exc:
            raise KeyStoreError(
                f"Failed to parse decrypted private key for profile {profile_id}: {exc}"
            ) from exc

    def store_fingerprint(self, profile_id: str, fingerprint: str) -> None:
        """Update the stored host fingerprint for *profile_id*."""
        entry = self._get_entry(profile_id)
        entry.host_fingerprint = fingerprint
        self._db.commit()

    def get_fingerprint(self, profile_id: str) -> str:
        """Return the stored host fingerprint for *profile_id*."""
        return self._get_entry(profile_id).host_fingerprint

    def export_public_key(self, profile_id: str) -> str:
        """Return the OpenSSH public key string for *profile_id*."""
        return self._get_entry(profile_id).public_key_openssh

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _encrypt(self, plaintext: bytes) -> bytes:
        """Fernet-encrypt *plaintext* and return the ciphertext token."""
        return self._fernet.encrypt(plaintext)

    def _decrypt(self, ciphertext: bytes) -> bytes:
        """Fernet-decrypt *ciphertext* and return the plaintext bytes."""
        return self._fernet.decrypt(ciphertext)

    def _get_entry(self, profile_id: str) -> KeyStoreEntry:
        """Retrieve KeyStoreEntry by profile_id or raise KeyNotFoundError."""
        entry = (
            self._db.query(KeyStoreEntry)
            .filter(KeyStoreEntry.profile_id == profile_id)
            .first()
        )
        if entry is None:
            raise KeyNotFoundError(
                f"No key found for profile_id={profile_id!r}"
            )
        return entry


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------


def _key_algorithm(key: paramiko.PKey) -> str:
    """Map a paramiko key name to a human-readable algorithm label."""
    name = key.get_name().lower()
    if "ed25519" in name:
        return "ED25519"
    if "rsa" in name:
        return "RSA"
    if "ecdsa" in name:
        return "ECDSA"
    if "dss" in name or "dsa" in name:
        return "DSA"
    # Fall back to the raw paramiko name, upper-cased.
    return key.get_name().upper()


def _pem_bytes_from_pkey(key: paramiko.PKey) -> bytes:
    """
    Re-serialise a paramiko PKey to unencrypted OpenSSH PEM bytes.

    paramiko 5.x uses a PyNaCl backend for Ed25519 keys and its
    ``write_private_key()`` call fails with ``AttributeError: 'Ed25519Key'
    object has no attribute 'private_key'``.  For Ed25519 we therefore
    extract the raw 32-byte seed from the nacl ``SigningKey`` and reconstruct
    a ``cryptography`` Ed25519PrivateKey for serialisation.

    RSA and ECDSA keys use ``write_private_key()`` normally.
    """
    if isinstance(key, paramiko.Ed25519Key):
        # nacl SigningKey exposes its 32-byte seed via bytes()
        raw_seed = bytes(key._signing_key)
        crypto_priv = asym_ed.Ed25519PrivateKey.from_private_bytes(raw_seed)
        return crypto_priv.private_bytes(
            encoding=Encoding.PEM,
            format=PrivateFormat.OpenSSH,
            encryption_algorithm=NoEncryption(),
        )

    # RSA / ECDSA — paramiko's write_private_key works fine
    buf = io.StringIO()
    key.write_private_key(buf)
    return buf.getvalue().encode("utf-8")


def _parse_private_key(
    pem_bytes: bytes,
    passphrase: str | None,
) -> paramiko.PKey:
    """
    Parse an SSH private key from raw PEM/OpenSSH bytes and return the
    appropriate paramiko PKey subclass instance.

    In paramiko 5.x the base ``PKey.from_private_key()`` classmethod
    instantiates ``cls(file_obj=…, password=…)``, but ``PKey.__init__``
    only accepts ``(msg, data)`` — so calling it on the bare ``PKey`` class
    raises ``TypeError``.  We work around this by first detecting the
    concrete key type with the ``cryptography`` library (the same strategy
    used internally by ``paramiko.PKey.from_path``), then delegating to the
    correct subclass.

    Parameters
    ----------
    pem_bytes:
        Raw PEM or OpenSSH private key bytes.
    passphrase:
        Passphrase protecting the key, or *None* if unprotected.

    Raises
    ------
    KeyStoreError
        Wraps paramiko.SSHException or ValueError if parsing fails.
    """
    pwd: bytes | None = passphrase.encode() if isinstance(passphrase, str) else None

    # Detect concrete key type via the cryptography serialisation layer.
    try:
        loaded = load_ssh_private_key(data=pem_bytes, password=pwd)
    except ValueError:
        # RSA/DSA/ECDSA keys are often in legacy PEM format, not OpenSSH format.
        loaded = load_pem_private_key(data=pem_bytes, password=pwd)

    if isinstance(loaded, asym_rsa.RSAPrivateKey):
        key_class: type[paramiko.PKey] = paramiko.RSAKey
    elif isinstance(loaded, asym_ed.Ed25519PrivateKey):
        key_class = paramiko.Ed25519Key
    elif isinstance(loaded, asym_ec.EllipticCurvePrivateKey):
        key_class = paramiko.ECDSAKey
    else:
        raise KeyStoreError(
            f"Unsupported private key type: {type(loaded).__name__}. "
            "Supported types: RSA, Ed25519, ECDSA."
        )

    file_obj = io.StringIO(pem_bytes.decode("utf-8"))
    return key_class.from_private_key(file_obj, password=passphrase)
