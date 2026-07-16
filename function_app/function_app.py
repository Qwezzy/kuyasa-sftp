"""
Kuyasa <-> Postbank (Standard Bank H2H) secure file transfer — demo functions.
Flatela (PTY) LTD t/a Khemo IT Solutions

push_payroll    : every minute, scans the 'outbox' container; PGP-encrypts each
                  file with the bank's public key and pushes it to the bank's
                  /Outbox over SFTP; archives the original.
poll_responses  : every minute, lists the bank's /Inbox; downloads new files,
                  PGP-decrypts with Kuyasa's private key, lands plaintext in
                  the 'inbox' container, then removes the remote file.

Security posture (mirrors production design):
  - All secrets fetched at runtime from Azure Key Vault via Managed Identity.
  - SFTP host key is PINNED against the fingerprint stored in Key Vault;
    connection is refused on mismatch (no AutoAddPolicy).
  - PGP end-to-end at application layer; storage encrypted at rest by Azure.
"""

import io
import logging
import os
from base64 import b64encode
from hashlib import sha256

import azure.functions as func
import paramiko
import pgpy
from azure.identity import DefaultAzureCredential
from azure.keyvault.secrets import SecretClient
from azure.storage.blob import BlobServiceClient

app = func.FunctionApp()

# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
_credential = DefaultAzureCredential()


def _secrets() -> SecretClient:
    return SecretClient(vault_url=os.environ["KEY_VAULT_URL"], credential=_credential)


def _blob_service() -> BlobServiceClient:
    return BlobServiceClient(account_url=os.environ["PAYROLL_STORAGE_URL"], credential=_credential)


def _host_fingerprint(key) -> str:
    """OpenSSH-style SHA256 fingerprint for a paramiko host key."""
    digest = sha256(key.asbytes()).digest()
    return "SHA256:" + b64encode(digest).decode().rstrip("=")


def _sftp_connect(sc: SecretClient) -> paramiko.SFTPClient:
    """Connect to the bank endpoint with key auth + pinned host key."""
    host = os.environ["SFTP_HOST"]
    port = int(os.environ.get("SFTP_PORT", "22"))
    username = os.environ["SFTP_USERNAME"]

    pkey = paramiko.RSAKey.from_private_key(
        io.StringIO(sc.get_secret("sftp-private-key").value)
    )
    expected_fp = sc.get_secret("sftp-host-fingerprint").value.strip()

    transport = paramiko.Transport((host, port))
    transport.connect(username=username, pkey=pkey)

    actual_fp = _host_fingerprint(transport.get_remote_server_key())
    if actual_fp != expected_fp:
        transport.close()
        raise ConnectionError(
            f"HOST KEY MISMATCH for {host}:{port} — expected {expected_fp}, got {actual_fp}. "
            "Refusing connection (possible MITM or endpoint change)."
        )
    logging.info("SFTP host key verified: %s", actual_fp)
    return paramiko.SFTPClient.from_transport(transport)


def _pgp_encrypt(data: bytes, armored_public_key: str) -> bytes:
    key, _ = pgpy.PGPKey.from_blob(armored_public_key)
    msg = pgpy.PGPMessage.new(data, file=True)
    enc_key = key
    if key.subkeys:  # encrypt to the encryption subkey when present
        for sub in key.subkeys.values():
            if sub.key_flags and any("Encrypt" in str(f) for f in map(str, sub.key_flags)):
                enc_key = sub
                break
    return bytes(enc_key.encrypt(msg))


def _pgp_decrypt(data: bytes, armored_private_key: str) -> bytes:
    key, _ = pgpy.PGPKey.from_blob(armored_private_key)
    msg = pgpy.PGPMessage.from_blob(data)
    decrypted = key.decrypt(msg).message
    return decrypted if isinstance(decrypted, (bytes, bytearray)) else str(decrypted).encode()


# ----------------------------------------------------------------------------
# push: outbox -> encrypt -> bank /Outbox -> archive
# ----------------------------------------------------------------------------
@app.timer_trigger(schedule="0 */1 * * * *", arg_name="timer", run_on_startup=False)
def push_payroll(timer: func.TimerRequest) -> None:
    sc = _secrets()
    bs = _blob_service()
    outbox = bs.get_container_client("outbox")
    archive = bs.get_container_client("archive")

    blobs = [b for b in outbox.list_blobs() if not b.name.endswith(".keep")]
    if not blobs:
        return

    bank_pub = sc.get_secret("bank-pgp-public").value
    remote_dir = os.environ.get("REMOTE_OUTBOX", "Outbox")
    sftp = _sftp_connect(sc)
    try:
        for blob in blobs:
            name = blob.name
            logging.info("push_payroll: processing %s", name)
            raw = outbox.download_blob(name).readall()

            ciphertext = _pgp_encrypt(raw, bank_pub)
            remote_path = f"{remote_dir}/{name}.pgp"
            with sftp.open(remote_path, "wb") as fh:
                fh.write(ciphertext)
            logging.info("push_payroll: uploaded %s (%d bytes encrypted)", remote_path, len(ciphertext))

            archive.upload_blob(name, raw, overwrite=True)
            outbox.delete_blob(name)
            logging.info("push_payroll: archived + cleared %s", name)
    finally:
        sftp.close()


# ----------------------------------------------------------------------------
# poll: bank /Inbox -> download -> decrypt -> inbox
# ----------------------------------------------------------------------------
@app.timer_trigger(schedule="15 */1 * * * *", arg_name="timer", run_on_startup=False)
def poll_responses(timer: func.TimerRequest) -> None:
    sc = _secrets()
    bs = _blob_service()
    inbox = bs.get_container_client("inbox")

    remote_dir = os.environ.get("REMOTE_INBOX", "Inbox")
    sftp = _sftp_connect(sc)
    try:
        try:
            entries = [e for e in sftp.listdir(remote_dir) if e != ".keep"]
        except FileNotFoundError:
            logging.warning("poll_responses: remote %s not found", remote_dir)
            return
        if not entries:
            return

        kuyasa_priv = sc.get_secret("kuyasa-pgp-private").value
        for entry in entries:
            remote_path = f"{remote_dir}/{entry}"
            logging.info("poll_responses: fetching %s", remote_path)
            with sftp.open(remote_path, "rb") as fh:
                payload = fh.read()

            try:
                plaintext = _pgp_decrypt(payload, kuyasa_priv)
                local_name = entry[:-4] if entry.lower().endswith(".pgp") else entry
            except Exception:
                logging.exception("poll_responses: decrypt failed for %s — storing raw for inspection", entry)
                plaintext, local_name = payload, f"UNDECRYPTED_{entry}"

            inbox.upload_blob(local_name, plaintext, overwrite=True)
            sftp.remove(remote_path)
            logging.info("poll_responses: landed %s in inbox and removed remote copy", local_name)
    finally:
        sftp.close()
