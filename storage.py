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
import time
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
def read_store():
    """For looking only: anything set here is NOT saved. Half the trips to the database of open_store."""
    with _lock:
        if DATABASE_URL:
            store = Store(_run(READ_MOST)[1].get)
        else:
            with _local_file(save=False) as store:
                pass
    yield store


# The database is far from the server, so every trip counts (about 0.15 s each). The connection is
# kept open between requests, and everything is read in one trip and saved in one more.
MAX_IDLE = 240  # seconds; an older connection may have been dropped silently, so open a new one
_conn = None
_last_used = 0.0

# Text, not jsonb: jsonb reorders keys and pocket numbers depend on order.
# Row level security keeps the table closed to Supabase's public web API.
SETUP = """BEGIN; SELECT pg_advisory_xact_lock(727501);
CREATE TABLE IF NOT EXISTS pockets_store (key text PRIMARY KEY, value text NOT NULL);
ALTER TABLE pockets_store ENABLE ROW LEVEL SECURITY; COMMIT"""
# "seen" is long and only needed for bank emails, so it is fetched on request.
READ_MOST = "SELECT key, value FROM pockets_store WHERE key <> 'seen'"
# One writer at a time, even while Render briefly runs two copies on deploy.
# The read is its own statement, so it sees what the previous writer saved.
LOCK_AND_READ = "BEGIN; SELECT pg_advisory_xact_lock(727501); " + READ_MOST


def _close():
    global _conn
    if _conn is not None:
        try:
            _conn.close()
        except Exception:
            pass
        _conn = None


def _connect():
    global _conn, _table_ready
    import psycopg

    # prepare_threshold=None: Supabase's transaction pooler has no prepared statements.
    # autocommit: BEGIN and COMMIT are sent by hand, together with the other statements.
    # ClientCursor: lets several statements with values travel in one trip.
    _conn = psycopg.connect(DATABASE_URL, prepare_threshold=None, connect_timeout=15, autocommit=True,
                            cursor_factory=psycopg.ClientCursor, keepalives_idle=30,
                            keepalives_interval=10, keepalives_count=3, tcp_user_timeout=10000)
    if not _table_ready:
        _conn.execute(SETUP)
        _table_ready = True


def _run(sql):
    """Run the first statements of a request. Returns the connection and the rows of the last one.
    A kept connection that turns out to be dead is replaced once; nothing was saved yet, so that is safe."""
    global _last_used
    import psycopg

    if _conn is not None and (_conn.closed or time.monotonic() - _last_used > MAX_IDLE):
        _close()
    reused = _conn is not None
    while True:
        try:
            if _conn is None:
                _connect()
            cur = _conn.execute(sql)
            while cur.nextset():
                pass
            rows = dict(cur.fetchall())
            _last_used = time.monotonic()
            return _conn, rows
        except BaseException as e:
            _close()
            if not reused or not isinstance(e, psycopg.OperationalError):
                raise
            reused = False


@contextmanager
def _postgres():
    global _last_used
    conn, rows = _run(LOCK_AND_READ)
    try:
        def read(key):
            if key == "seen" and key not in rows:
                row = conn.execute("SELECT value FROM pockets_store WHERE key = 'seen'").fetchone()
                rows[key] = row[0] if row else None
            return rows.get(key)

        store = Store(read)
        yield store
        if store.changes:
            values = ", ".join(["(%s, %s)"] * len(store.changes))
            conn.execute(
                f"INSERT INTO pockets_store (key, value) VALUES {values} "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value; COMMIT",
                [x for item in store.changes.items() for x in item],
            )
        else:
            conn.execute("COMMIT")
        _last_used = time.monotonic()
    except BaseException:
        _close()  # the database undoes everything that was not committed
        raise


def warm_up():
    """Connect while the page is still loading, so the first request does not wait for it."""
    if DATABASE_URL:
        try:
            with read_store():
                pass
        except Exception as e:
            print(f"Warm up failed: {type(e).__name__}")


@contextmanager
def _local_file(save=True):
    data = {}
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE) as f:
            data = json.load(f)
    store = Store(data.get)
    yield store
    if save and store.changes:
        data.update(store.changes)
        with open(DATA_FILE + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(DATA_FILE + ".tmp", DATA_FILE)
