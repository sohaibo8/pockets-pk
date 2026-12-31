"""Where the app keeps its data.

With DATABASE_URL set (Supabase), everything lives in one Postgres table.
Without it, data goes to a local file, which is only suitable for testing:
Render wipes local files whenever the free server sleeps.

    with open_store() as store:
        pockets = store.get("pockets", {})
        store.set("pockets", pockets)

Everything set inside one `with` block is saved together, or not at all. If the
database cannot be reached an error is raised; the app must never carry on with
empty data, because that would overwrite the real numbers with zeros.
"""
import json
import os
import re
import threading
from contextlib import contextmanager
from urllib.parse import quote

def safe_url(url):
    """Escape a password pasted as it is. An @ or / in it would otherwise break the link."""
    parts = re.fullmatch(r"(postgres(?:ql)?://[^:/@]+:)(.*)(@[^@]+)", url.strip())
    if not parts or not re.search(r"[@:/?#\[\]\s]|%(?![0-9A-Fa-f]{2})", parts[2]):
        return url.strip()
    return parts[1] + quote(parts[2], safe="") + parts[3]

DATABASE_URL = safe_url(os.environ.get("DATABASE_URL", ""))
DATA_FILE = os.environ.get("DATA_FILE", "local-data.json")

_lock = threading.Lock()
_table_ready = False


def is_permanent():
    return bool(DATABASE_URL)


class Store:
    def __init__(self, read):
        self._read = read
        self.changes = {}

    def get(self, key, default):
        if key in self.changes:
            return json.loads(self.changes[key])
        text = self._read(key)
        return default if text is None else json.loads(text)

    def set(self, key, value):
        self.changes[key] = json.dumps(value)


@contextmanager
def open_store():
    with _lock:
        with (_postgres() if DATABASE_URL else _local_file()) as store:
            yield store


@contextmanager
def _postgres():
    global _table_ready
    import psycopg

    # prepare_threshold=None: Supabase's transaction pooler has no prepared statements.
    with psycopg.connect(DATABASE_URL, prepare_threshold=None, connect_timeout=15) as conn:
        # One writer at a time, even while Render briefly runs two copies on deploy.
        conn.execute("SELECT pg_advisory_xact_lock(727501)")
        if not _table_ready:
            # Text, not jsonb: jsonb reorders keys and pocket numbers depend on order.
            conn.execute(
                "CREATE TABLE IF NOT EXISTS pockets_store (key text PRIMARY KEY, value text NOT NULL)"
            )
            # Keeps the table closed to Supabase's public web API.
            conn.execute("ALTER TABLE pockets_store ENABLE ROW LEVEL SECURITY")

        def read(key):
            row = conn.execute("SELECT value FROM pockets_store WHERE key = %s", (key,)).fetchone()
            return row[0] if row else None

        store = Store(read)
        yield store
        for key, value in store.changes.items():
            conn.execute(
                "INSERT INTO pockets_store (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (key, value),
            )
    _table_ready = True


@contextmanager
def _local_file():
    data = {}
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE) as f:
            data = json.load(f)
    store = Store(data.get)
    yield store
    if store.changes:
        data.update(store.changes)
        with open(DATA_FILE + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(DATA_FILE + ".tmp", DATA_FILE)
