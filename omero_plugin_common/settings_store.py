"""Shared PostgreSQL persistence rules for upload and metadata preferences."""

from contextlib import contextmanager
import json
import logging
import os

logger = logging.getLogger(__name__)


class UserSettingsStoreError(Exception):
    """A preferences write could not be confirmed."""


@contextmanager
def database_connection(driver, candidates, error_type, error_message):
    """Use the plugin's configured connection order, never logging a DSN or driver error.

    Inputs: connection candidates and driver. Output: first usable database connection.
    """
    for params in candidates:
        options = dict(params)
        if not os.environ.get("PGCONNECT_TIMEOUT"):
            options.setdefault("connect_timeout", 5)
        try:
            conn = driver.connect(**options)
        except error_type:
            raise
        except Exception as exc:
            logger.warning("Plugin database connection failed (%s)", type(exc).__name__)
            continue
        try:
            yield conn
        finally:
            try:
                conn.close()
            except Exception:
                logger.warning("Failed to close plugin database connection")
        return
    raise error_type(error_message)


def read_preferences(username, connect, table, query):
    """Distinguish a missing record from an unavailable DB. Page reads never run DDL.

    Inputs: account and plugin table. Output: saved preferences, empty mapping or None.
    """
    if not username or username == "root":
        return {}
    try:
        with connect() as conn, conn.cursor() as cur:
            if not _has_table(cur, table):
                return {}
            cur.execute(
                query("SELECT settings FROM {} WHERE username = %s", table), (username,)
            )
            row = cur.fetchone()
            return row[0] if row and isinstance(row[0], dict) else {}
    except Exception as exc:
        logger.warning("Cannot restore plugin preferences (%s)", type(exc).__name__)
        return None


def view_preferences(record, limits):
    """Expose only the switches and numeric limits that the plugin actually uses.

    Inputs: saved values and bounds. Output: valid display preferences only.
    """
    result = {
        key: record[key]
        for key in ("showAllProjects", "removeClearAll")
        if isinstance(record.get(key), bool)
    }
    for key, (low, high) in limits.items():
        value = record.get(key)
        if type(value) is int and low <= value <= high:
            result[key] = value
    return result


def _has_table(cur, table):
    """Inputs: cursor and table name. Output: whether the table already exists."""
    cur.execute("SELECT 1 WHERE to_regclass(quote_ident(%s)) IS NOT NULL", (table,))
    return bool(cur.fetchone())


def ensure_table(conn, table, create, *indexes):
    """Serialize only first use; ordinary requests never execute DDL.

    PostgreSQL can race on the type catalog even with IF NOT EXISTS. Take a
    transaction-scoped lock shared by all workers before the CREATE statement,
    so a waiter sees the preceding creator's commit at READ COMMITTED.

    Inputs: connection, table name and quoted DDL. Output: table available to all workers.
    """
    with conn.cursor() as cur:
        if _has_table(cur, table):
            return
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"omero.settings:{table}",),
        )
        cur.execute(create)
        for statement in indexes:
            cur.execute(statement)
    conn.commit()


def ensure_settings_table(conn, table, query):
    """The unique username constraint already supplies the lookup index.

    Inputs: connection, table and SQL composer. Output: preference schema ready for use.
    """
    ensure_table(
        conn,
        table,
        query(
            """
            CREATE TABLE IF NOT EXISTS {} (
                id SERIAL PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                settings JSONB NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
            """,
            table,
        ),
    )


def write_preferences(username, settings, connect, table, query, ensure_schema):
    """Return only after the upsert itself has returned a row and committed.

    Inputs: owner, JSON settings and plugin database helpers. Output: none on success.
    """
    try:
        payload = json.dumps(settings, allow_nan=False)
        statement = query(
            """
            INSERT INTO {} (username, settings, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (username)
            DO UPDATE SET settings = EXCLUDED.settings, updated_at = NOW()
            RETURNING 1
            """,
            table,
        )
        with connect() as conn:
            ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute(statement, (username, payload))
                if not cur.fetchone():
                    raise UserSettingsStoreError(
                        "User settings were not persisted to the database."
                    )
            conn.commit()
    except UserSettingsStoreError:
        raise
    except Exception as exc:
        logger.error("Preferences write failed (%s).", type(exc).__name__)
        raise UserSettingsStoreError("Could not save user settings.") from None
