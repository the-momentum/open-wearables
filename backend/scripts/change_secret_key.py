"""Move the encrypted provider secrets to a new SECRET_KEY.

Stop the API, worker and beat, set the new SECRET_KEY, then run with the previous one in PREVIOUS_SECRET_KEY:

    docker compose run --rm -e PREVIOUS_SECRET_KEY=<previous key> app uv run python scripts/change_secret_key.py
"""

import os
import sys

from app.config import settings
from app.database import SessionLocal
from app.services.provider_token_encryption_service import provider_token_encryption_service


def main() -> int:
    previous_key = os.environ.get("PREVIOUS_SECRET_KEY", "")
    if not previous_key:
        print("Set PREVIOUS_SECRET_KEY to the SECRET_KEY the provider secrets are encrypted with.")
        return 1
    if previous_key == settings.secret_key:
        print("PREVIOUS_SECRET_KEY equals SECRET_KEY: set SECRET_KEY to the new key.")
        return 1
    with SessionLocal() as db:
        try:
            result = provider_token_encryption_service.change_key(db, previous_key)
        except ValueError as exc:
            print(exc)
            return 1
    if result.no_marker:
        print("No provider secret is encrypted yet: start the containers with the new SECRET_KEY.")
        return 0
    print(f"Moved {result.reencrypted} encrypted value(s) to the new SECRET_KEY.")
    if result.undecryptable:
        print(f"{result.undecryptable} value(s) decrypt with neither key and were left as they are; run it again with")
        print(
            "the right PREVIOUS_SECRET_KEY. Until it finishes, the containers keep writing provider secrets plaintext."
        )
        return 1
    print("Done: start the API, worker and beat with the new SECRET_KEY.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
