"""Sync server for the trading journal.

Runs on your own computer, serves the journal page at http://localhost:8765 and
keeps it in step with a MariaDB or MySQL database. Start it with server/start.sh.
The connection details are in server/.env, which Git ignores. See server/README.md.

It stores and hands out data only. Building trades, statistics and merging all
happen in index.html.

API (JSON, this computer only):
  GET /api/status             {app, ok, db, change}
  GET /api/changes?since=N    {db, items: [{key, value, version, change, deleted, updated}], last, more}
                              (updated: when the server saved it, in ms)
  PUT /api/items/<key>        {base, value} or {base, deleted: true}
                              200 {key, version, change}, or 409 with the newer item
  GET /api/images/<sha256>    the image
  PUT /api/images/<sha256>    stores it; the name must be the SHA-256 of the contents
"""
import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pymysql

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ENV = os.path.join(HERE, ".env")
PORT = 8765  # browsers store data per address, port included, so keep this the same

PIECE = 256 * 1024             # image bytes per database message (the server's limit may be 1 MB)
PACK_OVER = 256 * 1024         # compress JSON longer than this
MAX_STORED = 700 * 1024        # longest JSON to store after compression
MAX_ITEM = 16 * 1024 * 1024    # largest request body for an item
MAX_IMAGE = 64 * 1024 * 1024
PAGE = 200                     # items per /api/changes reply

KEY = re.compile(r"settings|day:\d{4}-\d{2}-\d{2}|(?:note|gal|shot):[A-Za-z0-9_-]{1,100}")
SHA = re.compile(r"[0-9a-f]{64}")
STATIC = {  # the only files it will serve
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    **{f"/{n}.png": (f"{n}.png", "image/png") for n in
       ("favicon-32", "icon-192", "icon-512", "apple-touch-icon", "apple-touch-icon-precomposed")},
}


class TooBig(Exception):
    pass


def pack(value):
    """JSON text for the database. ASCII only, so it fits any character set."""
    text = json.dumps(value, separators=(",", ":"))
    if len(text) > PACK_OVER:
        text = "gz:" + base64.b64encode(zlib.compress(text.encode())).decode()
    if len(text) > MAX_STORED:
        raise TooBig("This item is too large to store.")
    return text


def unpack(text):
    if text is None:
        return None
    if text.startswith("gz:"):
        text = zlib.decompress(base64.b64decode(text[3:])).decode()
    return json.loads(text)


class Database:
    def __init__(self, config, prefix="journal_"):
        self.args = dict(host=config["host"], port=int(config["port"]), user=config["user"],
                         password=config["password"], database=config["database"],
                         charset="utf8mb3", connect_timeout=6, read_timeout=30, write_timeout=30)
        self.items, self.images, self.meta = (prefix + n for n in ("items", "image_parts", "meta"))
        self.ready = False
        self.setup_lock = threading.Lock()

    @contextlib.contextmanager
    def transaction(self):
        """A cursor on a new connection. Commits at the end, or rolls back on any error."""
        con = pymysql.connect(**self.args)
        try:
            with con.cursor() as cur:
                if not self.ready:
                    with self.setup_lock:
                        self.create_tables(cur)
                        con.commit()
                        self.ready = True
                yield cur
            con.commit()
        except BaseException:
            with contextlib.suppress(Exception):
                con.rollback()
            raise
        finally:
            with contextlib.suppress(Exception):
                con.close()

    def create_tables(self, cur):
        cur.execute("SHOW TABLES")
        have = {row[0] for row in cur.fetchall()}
        end = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb3 COLLATE=utf8mb3_bin"
        if self.items not in have:
            cur.execute(f"""CREATE TABLE IF NOT EXISTS {self.items} (
                item_key VARCHAR(120) PRIMARY KEY, value LONGTEXT, version INT NOT NULL,
                change_no BIGINT NOT NULL, deleted TINYINT NOT NULL DEFAULT 0,
                updated TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY (change_no)) {end}""")
        if self.images not in have:
            cur.execute(f"""CREATE TABLE IF NOT EXISTS {self.images} (
                sha CHAR(64), part INT, data MEDIUMBLOB NOT NULL, PRIMARY KEY (sha, part)) {end}""")
        if self.meta not in have:
            cur.execute(f"CREATE TABLE IF NOT EXISTS {self.meta} (name VARCHAR(20) PRIMARY KEY, n BIGINT NOT NULL) {end}")
        # db_id tells a browser if the database was replaced, so it knows to start its sync over.
        cur.execute(f"INSERT IGNORE INTO {self.meta} VALUES ('change', 0), ('db_id', %s)", (secrets.randbits(48),))

    def status(self, cur):
        cur.execute(f"SELECT name, n FROM {self.meta}")
        meta = dict(cur.fetchall())
        return {"db": str(meta["db_id"]), "change": meta["change"]}

    COLUMNS = "item_key, value, version, change_no, deleted, ROUND(UNIX_TIMESTAMP(updated) * 1000)"

    @staticmethod
    def item(row):
        return {"key": row[0], "value": unpack(row[1]), "version": row[2], "change": row[3], "deleted": bool(row[4]), "updated": int(row[5])}

    def changes(self, since):
        with self.transaction() as cur:
            db = self.status(cur)["db"]
            cur.execute(f"""SELECT {self.COLUMNS} FROM {self.items}
                            WHERE change_no > %s ORDER BY change_no LIMIT {PAGE + 1}""", (since,))
            rows = cur.fetchall()
        items = [self.item(r) for r in rows[:PAGE]]
        return {"db": db, "items": items, "last": items[-1]["change"] if items else since, "more": len(rows) > PAGE}

    def save(self, key, base, value, deleted):
        """Returns (True, item) if saved, or (False, newer item) if `base` is out of date."""
        text = None if deleted else pack(value)
        with self.transaction() as cur:
            # Locking the counter first makes saves take turns, so change numbers
            # become visible in order and no computer can skip one.
            cur.execute(f"SELECT n FROM {self.meta} WHERE name = 'change' FOR UPDATE")
            change = cur.fetchone()[0] + 1
            cur.execute(f"SELECT {self.COLUMNS} FROM {self.items} WHERE item_key = %s FOR UPDATE", (key,))
            row = cur.fetchone()
            if row:
                now = self.item(row)
                # Already saved, e.g. a retry after the reply was lost
                if now["deleted"] == deleted and (deleted or now["value"] == value):
                    return True, now
            if base != (row[2] if row else 0):
                return False, now if row else {"key": key, "value": None, "version": 0, "change": 0, "deleted": True, "updated": 0}
            version = base + 1
            cur.execute(f"""INSERT INTO {self.items} (item_key, value, version, change_no, deleted) VALUES (%s, %s, %s, %s, %s)
                            ON DUPLICATE KEY UPDATE value = VALUES(value), version = VALUES(version),
                            change_no = VALUES(change_no), deleted = VALUES(deleted)""", (key, text, version, change, int(deleted)))
            cur.execute(f"UPDATE {self.meta} SET n = %s WHERE name = 'change'", (change,))
        return True, {"key": key, "version": version, "change": change}

    def save_image(self, sha, data):
        with self.transaction() as cur:
            cur.execute(f"SELECT 1 FROM {self.images} WHERE sha = %s LIMIT 1", (sha,))
            if cur.fetchone():
                return
            for n in range(0, len(data), PIECE):
                cur.execute(f"INSERT IGNORE INTO {self.images} VALUES (%s, %s, %s)", (sha, n // PIECE, data[n:n + PIECE]))

    def image(self, sha):
        with self.transaction() as cur:
            cur.execute(f"SELECT data FROM {self.images} WHERE sha = %s ORDER BY part", (sha,))
            return b"".join(row[0] for row in cur.fetchall()) or None


def image_type(data):
    """Only real image types, so a stored file can never be shown as a web page."""
    for start, kind in ((b"\x89PNG", "png"), (b"\xff\xd8", "jpeg"), (b"GIF8", "gif"), (b"BM", "bmp")):
        if data.startswith(start):
            return "image/" + kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypavif", b"ftypheic"):
        return "image/" + data[8:12].decode()
    return "application/octet-stream"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *args):
        pass

    def send(self, status, body=b"", kind="application/json", **headers):
        if not isinstance(body, bytes):
            body = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in {"Cache-Control": "no-store", **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def refuse(self, status, message):
        self.close_connection = True  # any request body is left unread
        self.send(status, {"error": message})

    def from_journal(self):
        """Refuse other websites: wrong Host (DNS tricks) or a foreign Origin."""
        port = self.server.server_address[1]
        if self.headers.get("Host") != f"localhost:{port}":
            return False
        origin = self.headers.get("Origin")
        return origin in (None, f"http://localhost:{port}") and self.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site")

    def body(self, limit):
        """The request body, or None after sending an error."""
        length = self.headers.get("Content-Length", "")
        if not length.isdigit():
            return self.refuse(411, "A length is needed.")
        if int(length) > limit:
            return self.refuse(413, "Too large.")
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            return self.refuse(400, "The upload was cut short.")
        return data

    def do_GET(self):
        url = urlsplit(self.path)
        port = self.server.server_address[1]
        if not url.path.startswith("/api/"):
            # One address only: 127.0.0.1 would count as a different site, with an empty journal
            if self.headers.get("Host") != f"localhost:{port}":
                return self.send(302, b"", "text/plain", Location=f"http://localhost:{port}/")
            if url.path not in STATIC:
                return self.refuse(404, "Not found.")
            name, kind = STATIC[url.path]
            with open(os.path.join(ROOT, name), "rb") as f:
                data = f.read()
            if name == "index.html":
                data = self.server.page(data)
            return self.send(200, data, kind, Cache_Control="no-cache")
        self.api(self.get, url)

    do_HEAD = do_GET

    def do_PUT(self):
        self.api(self.put, urlsplit(self.path))

    def api(self, action, url):
        if not self.from_journal():
            return self.refuse(403, "Only the journal on this computer can use this.")
        try:
            action(url)
        except TooBig as e:
            self.refuse(413, str(e))
        except pymysql.err.MySQLError as e:
            print(f"Database problem: {type(e).__name__} {e.args}", flush=True)
            self.refuse(503, "Can't reach the database.")
        except ConnectionError:
            self.close_connection = True

    def get(self, url):
        db = self.server.db
        if url.path == "/api/status":
            status = {"app": "trading-journal", "ok": False}
            try:
                with db.transaction() as cur:
                    status.update(db.status(cur), ok=True)
            except pymysql.err.MySQLError as e:
                print(f"Database problem: {type(e).__name__} {e.args}", flush=True)
            return self.send(200, status)
        if url.path == "/api/changes":
            since = parse_qs(url.query).get("since", ["0"])[0]
            if not re.fullmatch(r"[0-9]{1,18}", since):
                return self.refuse(400, "Bad change number.")
            return self.send(200, db.changes(int(since)))
        sha = url.path[len("/api/images/"):]
        if url.path.startswith("/api/images/") and SHA.fullmatch(sha):
            data = db.image(sha)
            if data is None:
                return self.refuse(404, "No such image.")
            return self.send(200, data, image_type(data), Cache_Control="private, max-age=31536000, immutable")
        self.refuse(404, "Not found.")

    def put(self, url):
        db = self.server.db
        if url.path.startswith("/api/items/"):
            key = unquote(url.path[len("/api/items/"):])
            if not KEY.fullmatch(key):
                return self.refuse(400, "Bad key.")
            data = self.body(MAX_ITEM)
            if data is None:
                return
            try:
                doc = json.loads(data)
                base, deleted = doc["base"], doc.get("deleted", False)
                good = type(base) is int and base >= 0 and type(deleted) is bool and (deleted or isinstance(doc["value"], dict))
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                good = False
            if not good:
                return self.refuse(400, "Bad item.")
            saved, item = db.save(key, base, doc.get("value"), deleted)
            if saved:
                return self.send(200, {k: item[k] for k in ("key", "version", "change")})
            return self.send(409, item)
        sha = url.path[len("/api/images/"):]
        if url.path.startswith("/api/images/") and SHA.fullmatch(sha):
            data = self.body(MAX_IMAGE)
            if data is None:
                return
            if hashlib.sha256(data).hexdigest() != sha:
                return self.refuse(400, "The image doesn't match its name.")
            db.save_image(sha, data)
            return self.send(200, {"sha": sha})
        self.refuse(404, "Not found.")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, db, port=PORT):
        super().__init__(("127.0.0.1", port), Handler)  # this computer only
        self.db = db

    def page(self, html):
        """Marks the page, so the journal knows to sync. The public site has no marker."""
        return html.replace(b"<head>", b'<head>\n<meta name="journal-sync" content="1">', 1)


def load_env(path=ENV):
    """Read the connection details. Values are used exactly as written after the =."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = [line.strip() for line in f]
    except FileNotFoundError:
        sys.exit("server/.env is missing. Copy server/env.example to server/.env and fill in your database details.")
    env = {"DB_PORT": "3306"}
    for line in lines:
        name, eq, value = line.partition("=")
        if eq and not line.startswith("#"):
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            env[name.strip()] = value
    missing = [n for n in ("DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME") if not env.get(n)]
    if missing:
        sys.exit("Fill in " + ", ".join(missing) + " in server/.env.")
    if not env["DB_PORT"].isdigit():
        sys.exit("DB_PORT in server/.env must be a number.")
    return {"host": env["DB_HOST"], "port": int(env["DB_PORT"]), "user": env["DB_USER"],
            "password": env["DB_PASSWORD"], "database": env["DB_NAME"]}


def already_running():
    try:
        with urllib.request.urlopen(f"http://localhost:{PORT}/api/status", timeout=10) as r:
            return json.load(r).get("app") == "trading-journal"
    except (OSError, ValueError):
        return False


def main():
    db = Database(load_env())
    try:
        server = Server(db)
    except OSError as e:
        if already_running():
            sys.exit(f"The journal is already running at http://localhost:{PORT}")
        sys.exit(f"Can't use port {PORT}: {e.strerror}. Another program may be using it.")
    print(f"Journal: http://localhost:{PORT}   (Ctrl+C to stop)")
    try:
        with db.transaction():
            print("Database: connected")
    except pymysql.err.MySQLError as e:
        print(f"Database: can't connect ({e.args[-1]}). The journal still opens; it will keep trying."
              "\nIf the details are wrong, edit server/.env and start again.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
