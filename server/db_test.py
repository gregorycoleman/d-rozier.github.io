"""Checks that this computer can reach and use the journal database on the NAS.

Run:  Mac      python3 db_test.py
      Windows  py db_test.py

It asks for the connection details and doesn't save them. It creates one small
test table, then deletes it. It doesn't touch any other table.
"""
import getpass, json, os, secrets, socket, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))


def ask(label, default=""):
    return input(f"{label}{f' [{default}]' if default else ''}: ").strip() or default


def ok(msg):
    print("  OK    " + msg)


def fail(msg, hint=""):
    print("  FAIL  " + msg)
    if hint:
        print("        " + hint)
    sys.exit(1)


def read_exact(sock, n):
    data = b""
    while len(data) < n:
        part = sock.recv(n - len(data))
        if not part:
            break
        data += part
    return data


def greeting(host, port):
    """Step 1: reach the port and read the server's first message (no login)."""
    start = time.time()
    try:
        with socket.create_connection((host, port), timeout=8) as s:
            ms = round((time.time() - start) * 1000)
            s.settimeout(8)
            head = read_exact(s, 4)
            body = read_exact(s, int.from_bytes(head[:3], "little"))
    except socket.gaierror:
        fail(f"Can't find a machine called {host}.", "Check the name, or use the NAS's 100.x.y.z address from the Tailscale app.")
    except ConnectionRefusedError:
        fail("The NAS answered, but nothing is listening on that port.", "Turn on TCP/IP connections in the MariaDB 10 package, and check the port.")
    except (TimeoutError, socket.timeout):
        fail("No answer.", "Check Tailscale is connected on both machines, and that the Synology firewall allows the port.")
    except OSError as e:
        fail(f"Couldn't connect: {e}")
    if body[:1] == b"\xff":
        fail("The database refused this computer: " + body[3:].decode("utf-8", "replace"), "The database user's host setting doesn't allow this address.")
    if body[:1] != b"\x0a":
        fail("Something answered, but it isn't MariaDB or MySQL.", "Check the port.")
    version = body[1:].split(b"\0", 1)[0].decode("ascii", "replace").replace("5.5.5-", "", 1)
    ok(f"Reached the database server in {ms} ms, version {version}")


def load_pymysql():
    """Import PyMySQL, installing it into a private folder beside this file if needed."""
    try:
        import pymysql
        return pymysql
    except ImportError:
        pass
    env = os.path.join(HERE, ".venv")
    py = os.path.join(env, "Scripts", "python.exe") if os.name == "nt" else os.path.join(env, "bin", "python")
    if os.path.abspath(sys.prefix) == os.path.abspath(env):
        sys.exit("PyMySQL was installed but won't load. Delete the .venv folder and try again.")
    print("Setting up (first run only)...")
    subprocess.check_call([sys.executable, "-m", "venv", env])
    subprocess.check_call([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "PyMySQL"])
    sys.exit(subprocess.call([py, os.path.abspath(__file__)]))


def main():
    if sys.version_info < (3, 8):
        sys.exit("This needs Python 3.8 or later.")
    pymysql = load_pymysql()
    print("Journal database test\n")
    host = ask("NAS Tailscale name or 100.x address")
    if not host:
        sys.exit("An address is needed.")
    port = int(ask("Port", "3306"))
    user = ask("Database user", "journal")
    name = ask("Database name", "journal")
    password = getpass.getpass("Password (hidden as you type): ")
    print()
    greeting(host, port)

    def connect():
        return pymysql.connect(host=host, port=port, user=user, password=password, database=name,
                               charset="utf8mb3", autocommit=True, connect_timeout=8, read_timeout=20, write_timeout=20)
    try:
        a = connect()
        b = connect()
    except pymysql.err.OperationalError as e:
        hints = {1045: "Wrong user name or password, or that user isn't allowed from this address.",
                 1044: "That user has no access to this database.", 1049: "That database doesn't exist yet."}
        fail(f"Login failed: {e.args[-1]}", hints.get(e.args[0], ""))
    ca, cb = a.cursor(), b.cursor()
    ca.execute("SELECT USER(), @@max_allowed_packet")
    seen_as, packet = ca.fetchone()
    ok(f"Logged in. The NAS sees this computer as {seen_as}")

    table = "conn_test_" + secrets.token_hex(4)
    try:
        ca.execute(f"CREATE TABLE {table} (k VARCHAR(100) COLLATE utf8mb3_bin PRIMARY KEY, v LONGTEXT, img LONGBLOB, version INT) ENGINE=InnoDB DEFAULT CHARSET=utf8mb3")
        try:
            # JSON escapes accents and emoji to plain ASCII, so utf8mb3 can hold them
            text, image = "Plan: café € 📈", os.urandom(2 * 1024 * 1024)
            ca.execute(f"INSERT INTO {table} VALUES ('day:test', %s, %s, 1)", (json.dumps(text), image))
            cb.execute(f"SELECT v, img FROM {table}")
            v, img = cb.fetchone()
            if json.loads(v) != text or img != image:
                fail("Data came back different from what was saved.")
            ok("Saved and read back text, emoji and a 2 MB image")
            sql = f"UPDATE {table} SET version = 2 WHERE k = 'day:test' AND version = 1"
            first, second = ca.execute(sql), cb.execute(sql)
            if (first, second) != (1, 0):
                fail("The out-of-date check didn't work.", f"Got {first}, {second}; expected 1, 0.")
            ok("A second, out-of-date save is refused")
        finally:
            ca.execute(f"DROP TABLE {table}")
        ok("Test table removed")
    except pymysql.err.MySQLError as e:
        fail(f"Database error: {e.args[-1]}", "Check the user has all privileges on this database.")
    ok(f"Largest single upload allowed: {packet // (1024 * 1024)} MB")
    print("\nAll good. This computer can use the database.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
