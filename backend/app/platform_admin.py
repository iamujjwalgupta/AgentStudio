"""Who administers the platform, from the server itself: the way the first administrator is made.

    python -m app.platform_admin list
    python -m app.platform_admin grant someone@example.com
    python -m app.platform_admin revoke someone@example.com

The account must exist already. Given by name to an account rather than by an address in the
settings, which whoever signed up with it first would get. In the platform's trail like the rest.
"""

import argparse
import asyncio
import sys

from app.core.config import get_settings
from app.db.session import build_engine, build_sessionmaker
from app.repositories import platform_admin as store
from app.repositories.platform_admin import PlatformRefused

ACTOR = {"id": None, "name": "Command line on the server"}


async def _run(what: str, email: str | None, url: str) -> int:
    engine = build_engine(url)
    try:
        async with build_sessionmaker(engine)() as session:
            if what == "list":
                for a in await store.admins(session):
                    print(f"{a['email']}  {a['name']}  (given by {a['grantedBy'] or 'unknown'})")
                return 0
            assert email is not None
            if what == "grant":
                await store.add_admin(session, ACTOR, email)
            else:
                found = next((a for a in await store.admins(session) if a["email"].lower() == email.lower()), None)
                if found is None:
                    raise PlatformRefused(404, "That is not a platform administrator.")
                await store.remove_admin(session, ACTOR, found["id"])
            await session.commit()
            print("Done.")
            return 0
    except PlatformRefused as e:
        print(e.message, file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Who administers the platform.")
    sub = p.add_subparsers(dest="what", required=True)
    sub.add_parser("list")
    for name in ("grant", "revoke"):
        sub.add_parser(name).add_argument("email")
    a = p.parse_args(argv)
    return asyncio.run(_run(a.what, getattr(a, "email", None), get_settings().database_url))


if __name__ == "__main__":
    raise SystemExit(main())
