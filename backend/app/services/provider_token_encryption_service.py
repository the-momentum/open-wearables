"""Brings the stored provider secrets (OAuth tokens, webhook secrets) in line with the encryption schedule
(``app.utils.token_encryption``).

Once encryption started, plaintext values are encrypted; before that (or without the marker, after a downgrade)
encrypted ones are decrypted. A row is updated only while it still holds what was read, so a refresh wins.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.config import settings
from app.database import DbSession
from app.integrations.redis_client import get_redis_client
from app.repositories.provider_token_encryption_repository import SECRET_COLUMNS, ProviderTokenEncryptionRepository
from app.utils.exceptions import TokenDecryptionError
from app.utils.token_encryption import (
    ENCRYPTED_MARK,
    decrypt_token,
    encrypt_token,
    encryption_started,
    key_fingerprint,
)

BATCH_SIZE = 500
# After a run that found nothing, the same sweep skips its scan for this long. Only while the marker exists: after a
# downgrade a process can still write ciphertext for a minute, and the next run must decrypt it.
CLEAN_SKIP_SECONDS = 3600


class TokenSweep(StrEnum):
    ENCRYPT = "encrypt"
    DECRYPT = "decrypt"


def _clean_key(sweep: TokenSweep) -> str:
    return f"provider_token_encryption:clean:{sweep.value}"


@dataclass
class TokenSweepResult:
    sweep: TokenSweep
    updated: int = 0
    # Rows written between the read and the update: left as they are, picked up on the next run if still due
    changed_meanwhile: int = 0
    # Encrypted with another SECRET_KEY: left as they are
    undecryptable: int = 0
    # The schedule changed during the run (a downgrade dropped the marker): the rest is left to the next run
    interrupted: bool = False
    # A recent run of the same sweep found nothing to change, so this one didn't scan
    skipped: bool = False


def _sweep_for(start: datetime | None) -> TokenSweep:
    return TokenSweep.ENCRYPT if encryption_started(start) else TokenSweep.DECRYPT


def _encrypt(value: str | None) -> str | None:
    # A value in a later release's format is left to that release, never encrypted twice
    return value if value is None or value.startswith(ENCRYPTED_MARK) else encrypt_token(value)


def _decrypt(value: str | None) -> str | None:
    return None if value is None else decrypt_token(value)


@dataclass
class KeyChangeResult:
    # Values encrypted with the previous key, now encrypted with the configured one
    reencrypted: int = 0
    # Encrypted with neither key: left as they are, and the marker keeps the previous key
    undecryptable: int = 0
    # The database has no marker: nothing is encrypted, so there was nothing to move
    no_marker: bool = False


class ProviderTokenEncryptionService:
    def __init__(self) -> None:
        self.repo = ProviderTokenEncryptionRepository()

    def run(self, db: DbSession, batch_size: int = BATCH_SIZE) -> TokenSweepResult:
        """Encrypt or decrypt the stored secrets, as the schedule says, committing each batch.

        Raises when the marker can't be read or was written with another SECRET_KEY: then nothing is changed.
        """
        start = self.repo.get_encryption_start(db)
        sweep = _sweep_for(start)
        result = TokenSweepResult(sweep)
        redis_client = get_redis_client()
        # Without the marker, not even a flag set before the downgrade (CLEAN_SKIP_SECONDS)
        if start is not None and redis_client.exists(_clean_key(sweep)):
            result.skipped = True
            return result
        convert = _encrypt if sweep is TokenSweep.ENCRYPT else _decrypt
        scanned = 0
        for columns in SECRET_COLUMNS:
            after_key = None
            while rows := self.repo.find_batch(
                db, columns, encrypted=sweep is TokenSweep.DECRYPT, after_key=after_key, limit=batch_size
            ):
                # Each commit releases the marker: a downgrade may have dropped it since
                if scanned and _sweep_for(self.repo.get_encryption_start(db)) is not sweep:
                    result.interrupted = True
                    return result
                scanned += len(rows)
                for key, stored in rows:
                    try:
                        replacement = tuple(convert(value) for value in stored)
                    except TokenDecryptionError:
                        result.undecryptable += 1
                        continue
                    if self.repo.replace_values(db, columns, key, stored, replacement):
                        result.updated += 1
                    else:
                        result.changed_meanwhile += 1
                db.commit()
                after_key = rows[-1].key
        # Without the marker, no flag (CLEAN_SKIP_SECONDS)
        if not scanned and self.repo.get_encryption_start(db) is not None:
            redis_client.set(_clean_key(sweep), 1, ex=CLEAN_SKIP_SECONDS)
        return result

    def change_key(self, db: DbSession, previous_key: str, batch_size: int = BATCH_SIZE) -> KeyChangeResult:
        """Move the stored secrets from ``previous_key`` to the configured SECRET_KEY, committing each batch.

        Run with the API, worker and beat stopped. A value already encrypted with the configured key is left alone,
        so a run that stopped halfway can be repeated. The marker takes the configured key last, and only when
        nothing was left undecryptable; the start of encryption doesn't move.
        """
        result = KeyChangeResult()
        marker = self.repo.get_marker(db)
        if marker is None:
            result.no_marker = True
            return result
        if marker.key_check not in (key_fingerprint(previous_key), key_fingerprint(settings.secret_key)):
            raise ValueError("The previous SECRET_KEY is not the one the provider secrets were encrypted with.")
        for columns in SECRET_COLUMNS:
            after_key = None
            while rows := self.repo.find_batch(db, columns, encrypted=True, after_key=after_key, limit=batch_size):
                for key, stored in rows:
                    replacement = tuple(self._reencrypt(value, previous_key, result) for value in stored)
                    if replacement != stored:
                        self.repo.replace_values(db, columns, key, stored, replacement)
                db.commit()
                after_key = rows[-1].key
        if not result.undecryptable:
            self.repo.set_marker_key(db, key_fingerprint(settings.secret_key))
            db.commit()
        return result

    @staticmethod
    def _reencrypt(value: str | None, previous_key: str, result: KeyChangeResult) -> str | None:
        if value is None or not value.startswith(ENCRYPTED_MARK):
            return value
        try:
            decrypt_token(value)
            return value
        except TokenDecryptionError:
            pass
        try:
            token = decrypt_token(value, previous_key)
        except TokenDecryptionError:
            result.undecryptable += 1
            return value
        result.reencrypted += 1
        return encrypt_token(token)


provider_token_encryption_service = ProviderTokenEncryptionService()
