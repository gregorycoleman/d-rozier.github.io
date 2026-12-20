"""Tests for server.py. Run from the repo folder:

    server/.venv/bin/python server/test_server.py

Uses the database in server/.env, but only its own tables, named
test_ plus 8 random characters, which it deletes at the end.
"""
import concurrent.futures
import hashlib
import http.client
import json
import os
import secrets
import tempfile
import time
import threading
import unittest

import server


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = server.load_env(os.environ.get("JOURNAL_ENV", server.ENV))
        cls.db = server.Database(cls.config, f"test_{secrets.token_hex(4)}_")
        cls.srv = server.Server(cls.db, 0)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        with cls.db.transaction() as cur:
            for table in (cls.db.items, cls.db.images, cls.db.meta):
                cur.execute(f"DROP TABLE IF EXISTS {table}")

    def call(self, method, path, body=None, headers=None):
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
        con.request(method, path, body, {"Host": f"localhost:{self.port}", **(headers or {})})
        r = con.getresponse()
        data = r.read()
        con.close()
        return r.status, json.loads(data) if r.getheader("Content-Type") == "application/json" else data, r

    def put(self, key, base, value=None, **more):
        return self.call("PUT", "/api/items/" + key, {"base": base, "value": value, **more})[:2]

    def changes(self, since=0):
        items, more = [], True
        while more:
            page = self.call("GET", f"/api/changes?since={since}")[1]
            items, more, since = items + page["items"], page["more"], page["last"]
        return items

    def test_save_and_read(self):
        value = {"body": "café € 📈 'quotes' \\ \" %s", "n": [1, 2.5, None, True]}
        status, saved = self.put("note:n1", 0, value)
        self.assertEqual((status, saved["version"]), (200, 1))
        got = [i for i in self.changes(saved["change"] - 1) if i["key"] == "note:n1"][0]
        self.assertEqual((got["value"], got["deleted"]), (value, False))
        self.assertLess(abs(got["updated"] / 1000 - time.time()), 120)

    def test_out_of_date_save_is_refused(self):
        self.put("day:2026-01-01", 0, {"a": 1})
        self.assertEqual(self.put("day:2026-01-01", 1, {"a": 2})[1]["version"], 2)
        status, newer = self.put("day:2026-01-01", 1, {"a": 3})
        self.assertEqual((status, newer["value"], newer["version"]), (409, {"a": 2}, 2))
        self.assertEqual(self.put("day:2026-01-01", 0, {"a": 4})[0], 409)
        self.assertEqual(self.put("day:2026-01-09", 5, {"a": 4})[0], 409)

    def test_repeating_a_save_is_harmless(self):
        first = self.put("note:again", 0, {"a": 1})
        self.assertEqual(self.put("note:again", 0, {"a": 1}), first)

    def test_delete_leaves_a_marker_and_can_be_undone(self):
        self.put("note:gone", 0, {"a": 1})
        status, gone = self.put("note:gone", 1, deleted=True)
        self.assertEqual(status, 200)
        got = [i for i in self.changes() if i["key"] == "note:gone"]
        self.assertEqual([(i["deleted"], i["value"], i["version"]) for i in got], [(True, None, 2)])
        self.assertEqual(self.put("note:gone", 1, {"a": 5})[0], 409)
        self.assertEqual(self.put("note:gone", 2, {"a": 5})[0], 200)

    def test_keys_are_case_sensitive(self):
        self.assertEqual(self.put("note:Ab", 0, {"a": 1})[0], 200)
        self.assertEqual(self.put("note:aB", 0, {"a": 2})[0], 200)

    def test_large_day(self):
        value = {"fills": [{"k": secrets.token_hex(4), "a": "Account", "s": "ES", "p": 5000.25 + i} for i in range(20000)]}
        self.assertGreater(len(json.dumps(value)), 1024 * 1024)
        self.assertEqual(self.put("day:2026-02-02", 0, value)[0], 200)
        self.assertEqual([i["value"] for i in self.changes() if i["key"] == "day:2026-02-02"], [value])

    def test_item_too_large_is_refused(self):
        self.assertEqual(self.put("note:huge", 0, {"a": secrets.token_hex(1024 * 1024)})[0], 413)

    def test_saves_at_the_same_time(self):
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            same = list(pool.map(lambda n: self.put("note:race", 0, {"n": n})[0], range(8)))
            many = list(pool.map(lambda n: self.put(f"note:many{n}", 0, {"n": n}), range(30)))
        self.assertEqual(sorted(same), [200] + [409] * 7)
        self.assertEqual({s for s, _ in many}, {200})
        self.assertEqual(len({i["change"] for _, i in many}), 30)

    def test_changes_come_in_pages(self):
        start = self.call("GET", "/api/status")[1]["change"]
        page, server.PAGE = server.PAGE, 3
        try:
            for n in range(7):
                self.put(f"note:page{n}", 0, {"n": n})
            self.assertEqual([i["key"] for i in self.changes(start)], [f"note:page{n}" for n in range(7)])
        finally:
            server.PAGE = page
        last = self.call("GET", "/api/status")[1]["change"]
        self.assertEqual(self.call("GET", f"/api/changes?since={last}")[1]["items"], [])

    def test_images(self):
        data = b"\x89PNG" + os.urandom(3 * 1024 * 1024)
        path = "/api/images/" + hashlib.sha256(data).hexdigest()
        self.assertEqual(self.call("GET", path)[0], 404)
        for _ in range(2):
            self.assertEqual(self.call("PUT", path, data)[0], 200)
        status, got, r = self.call("GET", path)
        self.assertEqual((status, r.getheader("Content-Type")), (200, "image/png"))
        self.assertTrue(got == data)
        self.assertEqual(self.call("PUT", path, b"something else")[0], 400)
        page = b"<script>alert(1)</script>"
        path = "/api/images/" + hashlib.sha256(page).hexdigest()
        self.call("PUT", path, page)
        self.assertEqual(self.call("GET", path)[2].getheader("Content-Type"), "application/octet-stream")

    def test_bad_requests(self):
        for key in ("other", "day:2026", "note:", "note:a%2Fb", "note:" + "x" * 101, "settings%0A"):
            self.assertEqual(self.put(key, 0, {"a": 1})[0], 400, key)
        for body in (b"nope", b"[]", {"value": {}}, {"base": 0}, {"base": -1, "value": {}}, {"base": True, "value": {}}, {"base": 0, "value": "x"}):
            self.assertEqual(self.call("PUT", "/api/items/settings", body)[0], 400, body)
        self.assertEqual(self.call("GET", "/api/changes?since=x")[0], 400)

    def test_other_websites_are_refused(self):
        for headers in ({"Origin": "https://example.com"}, {"Host": f"example.com:{self.port}"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            self.assertEqual(self.call("GET", "/api/changes", headers=headers)[0], 403, headers)
            self.assertEqual(self.call("PUT", "/api/items/settings", {"base": 0, "value": {}}, headers)[0], 403, headers)
        self.assertEqual(self.call("GET", "/api/changes", headers={"Origin": f"http://localhost:{self.port}", "Sec-Fetch-Site": "same-origin"})[0], 200)

    def test_only_the_journal_files_are_served(self):
        page = self.call("GET", "/")[1]
        self.assertIn(b"<title>", page)
        self.assertEqual(page.count(b'<meta name="journal-sync" content="1">'), 1)
        self.assertEqual(self.call("GET", "/icon-192.png?v=2")[0], 200)
        for path in ("/server/.env", "/.env", "/server/server.py", "/.git/config", "/../server/.env", "/%2e%2e/LICENSE", "/LICENSE"):
            self.assertEqual(self.call("GET", path)[0], 404, path)
        status, _, r = self.call("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        self.assertEqual((status, r.getheader("Location")), (302, f"http://localhost:{self.port}/"))

    def test_database_unreachable(self):
        srv = server.Server(server.Database({**self.config, "host": "127.0.0.1", "port": 1}), 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        mine, type(self).port = self.port, srv.server_address[1]
        try:
            self.assertEqual(self.call("GET", "/")[0], 200)
            self.assertEqual(self.call("GET", "/api/status")[1], {"app": "trading-journal", "ok": False})
            self.assertEqual(self.put("settings", 0, {"a": 1})[0], 503)
        finally:
            type(self).port = mine
            srv.shutdown()
            srv.server_close()


class EnvTest(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory(dir=server.HERE) as folder:
            path = os.path.join(folder, ".env")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            return server.load_env(path)

    def test_values(self):
        got = self.load("# note\r\n\r\nDB_HOST = nas \r\nDB_USER=me\r\nDB_PASSWORD=p#a=s s$1\"\r\nDB_NAME='journal'\r\n")
        self.assertEqual(got, {"host": "nas", "port": 3306, "user": "me", "password": 'p#a=s s$1"', "database": "journal"})

    def test_missing_details_are_named(self):
        with open(os.path.join(server.HERE, "env.example"), encoding="utf-8") as f:
            with self.assertRaisesRegex(SystemExit, "DB_HOST, DB_PASSWORD"):
                self.load(f.read())
        with self.assertRaisesRegex(SystemExit, "env.example"):
            server.load_env(os.path.join(server.HERE, "nothing-here"))


if __name__ == "__main__":
    unittest.main()
