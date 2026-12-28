"""Secrets at rest: sealed with a key derived from SECRET_KEY.

The bot token, the hosted-model API keys and each person's CalDAV password
live in the database, so they are in every snapshot an admin downloads and in
every restic copy. Until 1.0.0 they sat there in the clear (review 2026-09-23).

Fernet (AES-128-CBC + HMAC-SHA256) under an HKDF of SECRET_KEY. A value this
module wrote starts with `sealed:v1:`; anything else is a legacy plaintext
value, returned as it is and sealed on its next write.

Rotating SECRET_KEY makes every sealed value unreadable. That is logged and
the value reads as unset, so the fix is to enter it again in Administration;
it never crashes the app.
"""

import base64
import logging
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from hmbi.config import settings

logger = logging.getLogger(__name__)

PREFIX = "sealed:v1:"


@lru_cache(maxsize=4)
def _fernet(key: str) -> Fernet:
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=b"hmbi seal v1").derive(key.encode())
    return Fernet(base64.urlsafe_b64encode(raw))


def seal(value: str | None) -> str | None:
    if value is None or value == "" or str(value).startswith(PREFIX):
        return value
    return PREFIX + _fernet(settings.secret_key).encrypt(str(value).encode()).decode()


def unseal(value: str | None) -> str | None:
    if not value or not str(value).startswith(PREFIX):
        return value
    try:
        return _fernet(settings.secret_key).decrypt(str(value)[len(PREFIX):].encode()).decode()
    except InvalidToken:
        logger.error("a stored secret cannot be unsealed (SECRET_KEY changed?); treating it as unset")
        return None


def is_sealed(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)
