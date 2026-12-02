"""The backend accepts what the Next.js app produces: its session tokens and password hashes.

fixtures/node_auth.json was made by the Next.js app's own libraries (jose, bcryptjs);
see fixtures/make_node_auth.mjs.
"""

import json
from pathlib import Path

import jwt

from app.security.passwords import hash_password, verify_password
from app.security.sessions import issue_token, read_token

NODE = json.loads((Path(__file__).parent / "fixtures" / "node_auth.json").read_text())


def test_reads_a_session_token_made_by_the_nextjs_app():
    assert read_token(NODE["token"], NODE["secret"]) == NODE["userId"]


def test_rejects_an_expired_token():
    assert read_token(NODE["expiredToken"], NODE["secret"]) is None


def test_rejects_a_token_signed_with_another_secret():
    assert read_token(NODE["token"], "some-other-secret-0123456789-abcdefghijklmn") is None


def test_rejects_a_tampered_token():
    header, payload, signature = NODE["token"].split(".")
    forged = jwt.encode({"sub": "someone-else"}, "a-guessed-secret-0123456789-abcdefghijk", algorithm="HS256").split(
        "."
    )[1]
    assert read_token(f"{header}.{forged}.{signature}", NODE["secret"]) is None
    assert read_token("not-a-token", NODE["secret"]) is None


def test_issues_tokens_in_the_same_shape():
    token = issue_token(NODE["userId"], NODE["secret"], now=1_700_000_000)
    assert jwt.get_unverified_header(token) == {"alg": "HS256", "typ": "JWT"}
    claims = jwt.decode(token, NODE["secret"].encode(), algorithms=["HS256"], options={"verify_exp": False})
    assert claims == {"sub": NODE["userId"], "iat": 1_700_000_000, "exp": 1_700_000_000 + 7 * 24 * 3600}


def test_verifies_a_password_hash_made_by_the_nextjs_app():
    assert verify_password(NODE["password"], NODE["passwordHash"])
    assert not verify_password(NODE["password"] + "!", NODE["passwordHash"])


def test_long_passwords_match_bcryptjs_which_uses_the_first_72_bytes():
    assert verify_password(NODE["longPassword"], NODE["longPasswordHash"])
    assert verify_password("x" * 72 + "anything else", NODE["longPasswordHash"])


def test_own_hashes_round_trip_and_garbage_is_refused():
    h = hash_password("s3cret-enough")
    assert h.startswith("$2b$10$")
    assert verify_password("s3cret-enough", h)
    assert not verify_password("s3cret-enough", "not-a-bcrypt-hash")
