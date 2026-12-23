"""What a read-only query may not call. The transaction is read-only, so a query cannot change a
table; a function can still act where the transaction does not reach: another database, a file on
the server, another session, a listener, the web. Those are refused by name for every agent, and
an evaluation refuses, besides, any function the database's own people wrote that may have
effects (Postgres's "volatile"), since an evaluation's reads must leave nothing behind.

A database user that may only read is still the real protection: a view can call a function out
of sight of this. That is said under Connections and in the README.
"""

import re

import asyncpg

_OUTSIDE = re.compile(
    r"""(?:dblink\w*                                                # another database
      | (?:http|http_(?:get|post|put|patch|delete|head)|lambda_?invoke|invoke)  # the web
      | query_export_to_s3 | table_import_from_s3
      | pg_notify                                                 # listeners
      | pg_(?:terminate|cancel)_backend | pg_(?:try_)?advisory\w* | pg_sleep\w*          # other sessions
      | set_config | pg_reload_conf | pg_rotate_logfile\w* | pg_promote | pg_switch_wal  # the server
      | pg_create_restore_point | pg_wal_replay_\w+ | pg_(?:start_|stop_)?backup\w* | pg_log_\w+
      | pg_logical_\w+ | pg_replication_\w+ | pg_\w+_slot | pg_stat_reset\w* | pg_stat_statements_reset
      | pg_read_\w+ | pg_ls_\w+ | pg_stat_file | pg_file_\w+ | lo_\w+                     # files on the server
      | query_to_xml\w* | cursor_to_xml\w* | ts_stat | ts_rewrite)                        # SQL given as text
    """,
    re.X,
)
# A name being called: followed by its bracket, or by a comment that could hide one. Looked for
# in the whole text, strings included, so nothing about quoting can hide a call.
_CALLED = re.compile(r"([A-Za-z_][\w$]*)\"?\s*(?=\(|/\*|--)")


def called(sql: str) -> set[str]:
    return {n.lower() for n in _CALLED.findall(sql)}


def refuse_outside(sql: str) -> None:
    if re.search(r"u&\s*[\"']", sql, re.I):
        raise RuntimeError('Write names plainly in a read-only query: U&"…" is not allowed.')
    for name in sorted(called(sql)):
        if _OUTSIDE.fullmatch(name):
            raise RuntimeError(
                f"{name} is not allowed in a read-only query: it can act outside the query it is used in. Write the "
                "query without it."
            )


async def refuse_effects(conn: asyncpg.Connection, sql: str) -> None:
    """For an evaluation: raises when the query calls a function of the database's own that is
    not declared free of effects (stable or immutable)."""
    found = await conn.fetch(
        """select distinct p.proname from pg_proc p join pg_namespace n on n.oid = p.pronamespace
            where lower(p.proname) = any($1::text[]) and p.provolatile = 'v' and n.nspname <> 'pg_catalog'
            order by 1""",
        sorted(called(sql)),
    )
    if found:
        raise RuntimeError(
            f"{', '.join(r['proname'] for r in found)} may change something, so an evaluation does not call it. Give "
            "the case its own answer for this action, or have the function declared stable in the database."
        )
