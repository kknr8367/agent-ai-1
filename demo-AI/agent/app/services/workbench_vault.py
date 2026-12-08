"""Authenticated encryption for operator-scoped, purpose-bound integration keys."""

import base64
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..config import get_settings
from ..models import WorkbenchCredential


class VaultUnavailable(RuntimeError):
    pass


def _cipher() -> AESGCM:
    try:
        key = base64.b64decode(get_settings().workbench_vault_key, altchars=b"-_", validate=True)
        if len(key) != 32:
            raise ValueError
    except ValueError:
        raise VaultUnavailable("Configure WORKBENCH_VAULT_KEY with a base64-encoded random 32-byte key.") from None
    return AESGCM(key)


def _binding(row: WorkbenchCredential) -> bytes:
    return json.dumps(["workbench-v1", row.owner, row.id, row.kind, row.provider, row.model],
                      separators=(",", ":")).encode()


def seal(row: WorkbenchCredential, value: str) -> str:
    nonce = os.urandom(12)
    return base64.urlsafe_b64encode(nonce + _cipher().encrypt(nonce, value.encode(), _binding(row))).decode()


def unseal(row: WorkbenchCredential) -> str:
    try:
        blob = base64.b64decode(row.ciphertext, altchars=b"-_", validate=True)
        return _cipher().decrypt(blob[:12], blob[12:], _binding(row)).decode()
    except (InvalidTag, ValueError):
        raise VaultUnavailable("Credential could not be decrypted. Check the vault key or replace the credential.") from None
