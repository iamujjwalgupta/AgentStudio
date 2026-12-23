"""Keys of their own for connection secrets, and replacing one (app/security/crypto.py,
app/security/rotate.py): nothing is ever unreadable on the way, and a key that is missing is
said to be missing."""

import base64

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.security import rotate as rotation
from app.security.crypto import AUTH_SECRET_KEY, decrypt, encrypt, key_id_of, keyring, parse_keys
from tests.conftest import PASSWORD, make_settings, needs_db

AUTH = make_settings().auth_secret.get_secret_value()


def key(n: int) -> str:
    return base64.b64encode(bytes([n]) * 32).decode()


K1, K2 = f"k1:{key(1)}", f"k2:{key(2)}"


def test_without_keys_the_format_is_the_one_the_nextjs_app_reads():
    ring = keyring(AUTH)
    blob = encrypt("s3cret", ring)
    assert len(blob.split(".")) == 3 and key_id_of(blob) == AUTH_SECRET_KEY
    assert decrypt(blob, AUTH) == "s3cret" == decrypt(encrypt("s3cret", AUTH), ring)


def test_a_key_is_replaced_without_a_moment_when_something_cannot_be_opened():
    """Each step of README.md, "Encryption keys", with instances of the step before still running."""
    values = ["", f"auth-secret,{K1}", K1, f"{K1},{K2}", f"{K2},{K1}"]
    steps = [keyring(AUTH, v) for v in values]
    blobs = {i: encrypt(f"secret {i}", ring) for i, ring in enumerate(steps)}
    assert [key_id_of(b) for b in blobs.values()] == [AUTH_SECRET_KEY, AUTH_SECRET_KEY, "k1", "k1", "k2"]
    for i, ring in enumerate(steps):
        for j in range(min(i + 2, len(steps))):  # everything so far, and what the next step writes
            assert decrypt(blobs[j], ring) == f"secret {j}", (i, j)
    # After the old key is removed, only what it sealed is out of reach; AUTH_SECRET is not needed.
    last = keyring("another-auth-secret", K2)
    assert decrypt(blobs[4], last) == "secret 4"
    assert decrypt(blobs[2], last) == "" and decrypt(blobs[0], last) == ""


def test_the_key_id_cannot_be_changed_or_the_text_altered():
    ring = keyring(AUTH, f"{K1},{K2}")
    blob = encrypt("s3cret", ring)
    assert blob.startswith("v2.k1.") and "s3cret" not in blob
    assert decrypt(blob.replace("v2.k1.", "v2.k2."), ring) == ""
    # The same key under another id: the id is authenticated, not only used to find the key.
    assert decrypt(blob.replace("v2.k1.", "v2.other."), keyring(AUTH, f"other:{key(1)}")) == ""
    assert decrypt(".".join(blob.split(".")[2:]), ring) == ""
    assert decrypt(blob[:-4] + "AAA=", ring) == ""


def test_a_missing_key_is_told_apart_from_damaged_text(capsys):
    blob = encrypt("s3cret", keyring(AUTH, K1))
    assert decrypt(blob, keyring(AUTH, K2)) == ""
    assert "decryption_key_missing" in capsys.readouterr().out
    assert decrypt(blob[:-4] + "AAA=", keyring(AUTH, K1)) == ""
    assert "decryption_failed" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("value", "says"),
    [
        ("k1", "entry 1 must be written id:key"),
        (f"{K1},bad id:{key(2)}", "entry 2 must be written id:key"),
        (f"{K1},k1:{key(2)}", "twice"),
        (f"{K1},k2:{key(1)}", "the same key as another"),
        ("k1:" + base64.b64encode(b"short").decode(), "32 bytes"),
        ("k1:not base64!", "32 bytes"),
        (f"auth-secret:{key(1)}", "reserved"),
    ],
)
def test_unusable_keys_stop_the_app_from_starting_without_showing_the_key(value, says):
    with pytest.raises(ValidationError) as e:
        make_settings(encryption_keys=value)
    said = str(e.value)
    assert says in said
    for n in (1, 2):
        assert key(n) not in said


def test_keys_are_never_printed():
    ring = make_settings(encryption_keys=K1).secrets
    assert AUTH not in repr(ring) and key(1) not in repr(ring) and "x01" not in repr(ring)
    assert parse_keys(rotation.new_entry()) and parse_keys("") == []


# ---- on a database ----------------------------------------------------------------------


async def _connection(seed, org, name, blob):
    rows = await seed.sql(
        "insert into connections (org_id, name, kind, config, secret_enc) values (cast(:o as uuid), :n, 'postgres',"
        " '{}', :s) returning id::text as id",
        o=org, n=name, s=blob,
    )  # fmt: skip
    return rows[0].id


async def _blobs(seed, org):
    rows = await seed.sql(
        "select name, secret_enc from connections where org_id = cast(:o as uuid) order by name", o=org
    )
    return {r.name: r.secret_enc for r in rows}


@needs_db
async def test_rotation_moves_every_secret_and_reports_what_it_cannot_open(seed):
    org = (await seed.person("Ann", owns="Acme"))["org"]
    old, ring = keyring(AUTH, K1), keyring(AUTH, f"{K2},{K1}")
    await _connection(seed, org, "a derived", encrypt("one", AUTH))
    await _connection(seed, org, "b old key", encrypt("two", old))
    await _connection(seed, org, "c current", encrypt("three", ring))
    lost = await _connection(seed, org, "d lost key", encrypt("four", keyring(AUTH, f"gone:{key(9)}")))
    await _connection(seed, org, "e no secret", None)
    before = await _blobs(seed, org)
    maker = async_sessionmaker(seed.engine, expire_on_commit=False)

    looked = await rotation.rotate(maker, ring, apply=False, org_id=org)
    assert looked.by_key == {AUTH_SECRET_KEY: 1, "k1": 1, "k2": 1, "gone": 1}
    assert looked.outstanding == 3 and not looked.done and await _blobs(seed, org) == before
    assert any("NOT IN ENCRYPTION_KEYS" in line and "gone" in line for line in looked.lines(ring))

    done = await rotation.rotate(maker, ring, apply=True, org_id=org, batch=2)
    after = await _blobs(seed, org)
    assert (done.changed, done.failed, done.done) == (2, [lost], False)
    assert [decrypt(after[n], keyring("x", K2)) for n in ("a derived", "b old key", "c current")] == [
        "one", "two", "three",
    ]  # fmt: skip
    # What was already right, and what could not be opened, are exactly as they were.
    assert all(after[n] == before[n] for n in ("c current", "d lost key", "e no secret"))
    audit = await seed.sql(
        "select actor_name, detail from audit_events where org_id = cast(:o as uuid)"
        " and action = 'Re-encrypted connection secrets'",
        o=org,
    )
    assert sum(a.detail["count"] for a in audit) == 2 and {a.detail["key"] for a in audit} == {"k2"}

    # With the lost key back in the list, a second run finishes the job; a third changes nothing.
    ring = keyring(AUTH, f"{K2},{K1},gone:{key(9)}")
    again = await rotation.rotate(maker, ring, apply=True, org_id=org)
    assert (again.changed, again.done) == (1, True)
    final = await _blobs(seed, org)
    assert (await rotation.rotate(maker, ring, apply=True, org_id=org)).changed == 0
    assert await _blobs(seed, org) == final


@needs_db
async def test_rotation_moves_what_signing_in_to_a_server_keeps(seed):
    ann = await seed.person("Ann", owns="Acme")
    org, old, ring = ann["org"], keyring(AUTH, K1), keyring(AUTH, f"{K2},{K1}")
    server = await _connection(seed, org, "Server", None)
    await seed.sql(
        """insert into oauth_clients (connection_id, org_id, url, redirect_uri, service, client_id, client_secret_enc,
                                      auth_method)
           values (cast(:c as uuid), cast(:o as uuid), 'u', 'r', '{}', 'i', :s, 'none')""",
        c=server, o=org, s=encrypt("client", old),
    )  # fmt: skip
    await seed.sql(
        """insert into oauth_tokens (org_id, connection_id, user_id, access_enc, refresh_enc)
           values (cast(:o as uuid), cast(:c as uuid), cast(:u as uuid), :a, :r)""",
        o=org, c=server, u=ann["id"], a=encrypt("access", old), r=encrypt("refresh", ring),
    )  # fmt: skip
    maker = async_sessionmaker(seed.engine, expire_on_commit=False)
    looked = await rotation.rotate(maker, ring, apply=False, org_id=org)
    assert looked.by_key == {"k1": 2, "k2": 1} and not looked.done
    done = await rotation.rotate(maker, ring, apply=True, org_id=org)
    assert (done.changed, done.failed, done.done) == (2, [], True)
    [kept] = await seed.sql(
        """select client_secret_enc, access_enc, refresh_enc from oauth_tokens join oauth_clients using (connection_id)
            where oauth_tokens.org_id = cast(:o as uuid)""",
        o=org,
    )
    assert [decrypt(x, keyring("x", K2)) for x in kept] == ["client", "access", "refresh"]


@needs_db
async def test_a_missing_key_is_said_when_the_app_starts(seed):
    org = (await seed.person("Ann", owns="Acme"))["org"]
    await _connection(seed, org, "x", encrypt("four", keyring(AUTH, f"start-check:{key(9)}")))
    maker = async_sessionmaker(seed.engine, expire_on_commit=False)
    assert "start-check" in await rotation.warn_of_missing_keys(maker, keyring(AUTH, K1))
    assert "start-check" not in await rotation.warn_of_missing_keys(maker, keyring(AUTH, f"start-check:{key(9)}"))


@needs_db
async def test_connections_are_saved_and_read_with_the_new_key(client_for, seed):
    from tests.conftest import TEST_DATABASE_URL

    ann = await seed.person("Ann", owns="Acme")
    ctx = client_for(database_url=TEST_DATABASE_URL, encryption_keys=f"{K2},{K1}")
    async with ctx as client:
        r = await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        assert r.status_code == 200, r.text  # sessions still rest on AUTH_SECRET
        r = await client.post(
            "/api/connections",
            json={"name": "DB", "kind": "postgres", "config": {}, "secret": "postgresql://u:p@h/db"},
        )
        assert r.status_code == 200, r.text
    blob = (await _blobs(seed, ann["org"]))["DB"]
    assert key_id_of(blob) == "k2" and decrypt(blob, keyring(AUTH, K2)) == "postgresql://u:p@h/db"
