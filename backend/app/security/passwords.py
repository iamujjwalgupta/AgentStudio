"""Password hashes, compatible with the Next.js app (bcryptjs, cost 10).

bcryptjs uses only the first 72 bytes of a password; bcrypt 5 refuses longer
input instead. Truncating the same way gives the same answer for the same password.
"""

import bcrypt

ROUNDS = 10
_MAX_BYTES = 72


def _bytes(password: str) -> bytes:
    return password.encode("utf-8")[:_MAX_BYTES]


# Matches no password. Checked when there is no account, so the answer takes as long either way.
NO_ACCOUNT_HASH = "$2b$10$" + "." * 53


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_bytes(password), bcrypt.gensalt(rounds=ROUNDS)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(_bytes(password), password_hash.encode())
    except ValueError:  # not a bcrypt hash
        return False
