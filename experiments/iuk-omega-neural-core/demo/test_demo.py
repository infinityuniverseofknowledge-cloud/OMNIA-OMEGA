import json
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import server as core


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="omega-demo-test-")
        core.DATA_DIR = Path(self.temp.name)
        core.STATE_FILE = core.DATA_DIR / "state-v1.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_memory_dedup_and_contradiction_flag(self):
        a = core.add_item("memory", "A água ferve a 100 C")
        b = core.add_item("memory", " a água   ferve a 100 c ")
        c = core.add_item("memory", "A água não ferve a 100 C")
        self.assertFalse(a["duplicate"])
        self.assertTrue(b["duplicate"])
        self.assertTrue(c["contradiction"])
        self.assertEqual(len(core.load_state()["memory"]), 2)

    def test_snapshots_restore_and_import_dedup(self):
        core.add_item("memory", "checkpoint alpha")
        snap = core.snapshot(core.load_state(), "test snapshot")
        core.add_item("memory", "checkpoint beta")
        restored = json.loads((core.DATA_DIR / "snapshots" / f"{snap['id']}.json").read_text())
        result = core.import_state(restored["state"])
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(len(core.load_state()["memory"]), 2)
        saved = core.load_state()
        current = core.snapshot(saved, "restoration target")
        self.assertTrue(current["id"])

    def test_safe_arithmetic_and_rejections(self):
        self.assertTrue(core.verify_equation("2*(3+4)=14")["verified"])
        self.assertTrue(core.verify_equation(" 2*(3+4) = 14 ")["verified"])
        self.assertFalse(core.verify_equation("1/3=0")["verified"])
        for expr in ("__import__('os').system('echo x')=0", "2**13=8192", "1/0=0", "True=1"):
            with self.assertRaises(ValueError, msg=expr):
                core.verify_equation(expr)

    def test_import_validation_fails_closed(self):
        with self.assertRaises(ValueError):
            core.import_state({"schema_version": 99})
        with self.assertRaises(ValueError):
            core.validate_state({"schema_version": True, "revision": 0, "memory": [], "tasks": [], "experiments": []})
        with self.assertRaises(ValueError):
            core.validate_state({"schema_version": 1, "revision": True, "memory": [], "tasks": [], "experiments": []})
        self.assertFalse(core.STATE_FILE.exists())

    def test_snapshot_and_state_storage_limits_fail_closed(self):
        state = core.load_state()
        for i in range(core.MAX_SNAPSHOTS):
            core.snapshot(state, f"bounded-{i}")
        before = len(list((core.DATA_DIR / "snapshots").glob("*.json")))
        with self.assertRaises(ValueError):
            core.snapshot(state, "must not exceed cap")
        self.assertEqual(len(list((core.DATA_DIR / "snapshots").glob("*.json"))), before)
        core.add_item("memory", "preserve before oversized write")
        original = core.STATE_FILE.read_bytes()
        oversized = {"schema_version":1,"revision":0,"updated_at":"now","memory":[
            {"id":str(uuid.uuid4()),"text":"\x01"*4000,"created_at":"now"} for _ in range(core.MAX_ITEMS)],
            "tasks":[],"experiments":[]}
        with self.assertRaises(ValueError):
            core.write_state(oversized)
        self.assertEqual(core.STATE_FILE.read_bytes(), original)
        core.STATE_FILE.write_bytes(b"x" * (core.MAX_STATE_BYTES + 1))
        with self.assertRaises(RuntimeError):
            core.load_state()
        self.assertEqual(core.STATE_FILE.stat().st_size, core.MAX_STATE_BYTES + 1)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = core.BoundedThreadingHTTPServer(("127.0.0.1", 0), core.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close(); cls.thread.join(timeout=2)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="omega-demo-http-test-")
        core.DATA_DIR = Path(self.temp.name)
        core.STATE_FILE = core.DATA_DIR / "state-v1.json"

    def tearDown(self):
        self.temp.cleanup()

    def request(self, path, method="GET", data=None, headers=None):
        body = None if data is None else json.dumps(data).encode()
        h = {} if headers is None else dict(headers)
        if method == "POST" and headers is None: h["Origin"] = self.base
        if data is not None: h["Content-Type"] = "application/json"
        req = Request(self.base + path, data=body, method=method, headers=h)
        try:
            with urlopen(req, timeout=4) as r:
                raw=r.read(); body=json.loads(raw) if "application/json" in r.headers.get("Content-Type", "") else raw
                return r.status, r.headers, body
        except HTTPError as e:
            with e:
                raw=e.read()
            body=json.loads(raw) if "application/json" in e.headers.get("Content-Type", "") else raw
            return e.code, e.headers, body

    def test_snapshot_restore_and_task_lifecycle_endpoints(self):
        self.request("/api/memory", "POST", {"text":"nota preservada"})
        status, _, snap = self.request("/api/snapshots", "POST", {"label":"smoke"})
        self.assertEqual(status, 201)
        self.request("/api/memory", "POST", {"text":"nota posterior"})
        status, _, restored = self.request("/api/restore", "POST", {"id":snap["id"]})
        self.assertEqual(status, 200)
        status, _, state = self.request("/api/memory")
        self.assertEqual(status, 200)
        self.assertEqual([x["text"] for x in state["memory"]], ["nota preservada"])
        status, _, task = self.request("/api/tasks", "POST", {"text":"tarefa de teste"})
        self.assertEqual(status, 201)
        status, _, changed = self.request("/api/update", "POST", {"section":"tasks","id":task["item"]["id"],"status":"concluída"})
        self.assertEqual(status, 200)
        self.assertEqual(changed["updated"]["status"], "concluída")
        self.assertGreater(restored["revision"], 0)

    def test_corrupt_snapshot_restore_preserves_current_state(self):
        core.add_item("memory", "nota antes da restauração")
        snap = core.snapshot(core.load_state(), "integrity test")
        path = core.DATA_DIR / "snapshots" / f"{snap['id']}.json"
        path.write_text("[]", encoding="utf-8")
        status, _, body = self.request("/api/restore", "POST", {"id":snap["id"]})
        self.assertEqual(status, 400)
        self.assertIn("Snapshot incompatível", body["error"])
        self.assertEqual([x["text"] for x in core.load_state()["memory"]], ["nota antes da restauração"])
        self.assertEqual(len(list((core.DATA_DIR / "snapshots").glob("*.json"))), 1)

    def test_snapshot_list_skips_invalid_encoding(self):
        snap = core.snapshot(core.load_state(), "válido")
        (core.DATA_DIR / "snapshots" / "broken.json").write_bytes(b"\xff\xfe")
        status, _, body = self.request("/api/snapshots")
        self.assertEqual(status, 200)
        self.assertEqual([x["id"] for x in body["snapshots"]], [snap["id"]])

    def test_status_and_static_assets(self):
        status, headers, body = self.request("/api/status")
        self.assertEqual(status, 200)
        self.assertFalse(body["inference"]["available"])
        self.assertNotIn("torch", sys.modules, "default memory/status mode must not import PyTorch")
        self.assertEqual(body["training"]["state"], "não medido")
        self.assertIsNone(body["training"]["metrics"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/app.js")[0], 200)
        for path in ("/guia.html", "/privacidade.html"):
            status, headers, page = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn("text/html", headers["Content-Type"])
            self.assertIn("OMEGA", page if isinstance(page, str) else page.decode())

    def test_api_generation_memory_math_and_origin(self):
        status, _, body = self.request("/api/generate", "POST", {"prompt":"olá","max_new_tokens":8})
        self.assertEqual(status, 503)
        self.assertFalse(body["available"])
        status, _, _ = self.request("/api/generate", "POST", {"prompt":"olá","max_new_tokens":9999})
        self.assertEqual(status, 400)
        status, _, first = self.request("/api/memory", "POST", {"text":"nota de integração"})
        self.assertEqual(status, 201)
        status, _, duplicate = self.request("/api/memory", "POST", {"text":"NOTA de integração"})
        self.assertEqual(status, 200); self.assertTrue(duplicate["duplicate"])
        status, _, math = self.request("/api/math", "POST", {"expression":"4/2=2"})
        self.assertEqual(status, 200); self.assertTrue(math["verified"])
        status, _, _ = self.request("/api/math", "POST", {"expression":"__import__('os')=1"})
        self.assertEqual(status, 400)
        status, _, _ = self.request("/api/memory", "POST", {"text":"ataque de origem"}, {"Origin":"https://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("/api/memory", "POST", {"text":"sem origem"}, {"X-Probe":"missing-origin"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("/api/memory", "POST", {"text":"sec-fetch cross-site"}, {"Origin":self.base,"Sec-Fetch-Site":"cross-site"})
        self.assertEqual(status, 403)
        hostile = f"attacker.invalid:{self.httpd.server_port}"
        status, _, _ = self.request("/api/status", headers={"Host":hostile})
        self.assertEqual(status, 403)
        status, _, _ = self.request("/api/memory", "POST", {"text":"rebinding write"}, {"Host":hostile,"Origin":f"http://{hostile}"})
        self.assertEqual(status, 403)
        state = core.load_state()
        self.assertEqual(len(state["memory"]), 1)
        self.assertNotIn("test", state)
        self.assertIn("item", first)


if __name__ == "__main__":
    unittest.main(verbosity=2)
