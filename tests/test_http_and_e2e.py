import asyncio
import base64
import importlib.util
import io
import json
import re
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from earcraft.api import EarCraftService
from earcraft.config import MEDIA_DIR, PROJECT_ROOT, STATIC_DIR
from earcraft.seed import seed_db
from earcraft.web_app import create_starlette_app, create_stdlib_server


def _http_call(url, *, method="GET", headers=None, body=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read()


class LiveHTTPAndE2ETests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory(dir=PROJECT_ROOT))
        tmp_path = Path(self.tmp)
        self.service = EarCraftService(tmp_path / "test.sqlite3", MEDIA_DIR, STATIC_DIR)
        self.addCleanup(self.service.db.close)
        seed_db(self.service.db, MEDIA_DIR)
        self.httpd = create_stdlib_server(self.service, "127.0.0.1", 0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def test_http_206_partial_content_and_static_serving(self):
        demo_wav = MEDIA_DIR / "demo" / "adv_meeting_3m.wav"
        total = demo_wav.stat().st_size
        raw = demo_wav.read_bytes()

        # Full GET
        status, headers, _ = _http_call(f"{self.base}/media/demo/adv_meeting_3m.wav")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(int(headers.get("Content-Length")), total)

        # Range prefix: bytes=0-1023
        status, headers, chunk = _http_call(
            f"{self.base}/media/demo/adv_meeting_3m.wav",
            headers={"Range": "bytes=0-1023"},
        )
        self.assertEqual(status, 206)
        self.assertEqual(headers.get("Content-Range"), f"bytes 0-1023/{total}")
        self.assertEqual(len(chunk), 1024)
        self.assertEqual(chunk, raw[:1024])

        # Range suffix: bytes=-256
        status, headers, suffix = _http_call(
            f"{self.base}/media/demo/adv_meeting_3m.wav",
            headers={"Range": "bytes=-256"},
        )
        self.assertEqual(status, 206)
        self.assertEqual(headers.get("Content-Range"), f"bytes {total - 256}-{total - 1}/{total}")
        self.assertEqual(suffix, raw[-256:])

        # Invalid range -> 416
        status, headers, _ = _http_call(
            f"{self.base}/media/demo/adv_meeting_3m.wav",
            headers={"Range": f"bytes={total + 100}-{total + 200}"},
        )
        self.assertEqual(status, 416)
        self.assertEqual(headers.get("Content-Range"), f"bytes */{total}")

        # Static index + custom favicon.svg
        status, headers, html_bytes = _http_call(f"{self.base}/")
        self.assertEqual(status, 200)
        self.assertIn("EarCraft 1.0", html_bytes.decode("utf-8"))

        status, headers, svg_bytes = _http_call(f"{self.base}/favicon.svg")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", headers.get("Content-Type", ""))
        self.assertIn("<svg", svg_bytes.decode("utf-8"))

    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ("starlette", "httpx")),
                         "Starlette 和 httpx 是可选依赖")
    def test_starlette_app_206_and_api_if_installed(self):
        import httpx

        transport = httpx.ASGITransport(app=create_starlette_app(self.service))

        async def check():
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                res = await client.get("/media/demo/l0_primary.wav", headers={"Range": "bytes=0-511"})
                self.assertEqual(res.status_code, 206)
                self.assertEqual(len(res.content), 512)
                self.assertTrue(res.headers["content-range"].startswith("bytes 0-511/"))
                health = await client.get("/api/health")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["status"], "ok")

        asyncio.run(check())

    def test_cascade_delete_imported_clip_and_protect_demo(self):
        # Demo clips must be protected even with cascade=true
        status, _, body = _http_call(f"{self.base}/api/clips/l0_primary?cascade=true", method="DELETE")
        self.assertEqual(status, 400)
        self.assertIn("内置演示素材", json.loads(body)["error"])

        # Commit a local imported clip with auto-created task and an attempt
        wav_b64 = base64.b64encode(b"RIFFtest-audio-bytes").decode("ascii")
        status, _, body = _http_call(
            f"{self.base}/api/import/commit",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({
                "clip": {"id": "local_tmp_clip", "title": "临时导入", "pack_id": "local_imports", "level": "local"},
                "media": {"filename": "tmp_clip.wav", "base64": wav_b64},
                "subtitles": {"text": "1\n00:00:00,000 --> 00:00:01,500\nOpen the window.\n"},
                "auto_create_task": True,
            }).encode("utf-8"),
        )
        self.assertEqual(status, 201)
        created = json.loads(body)
        asset_path = self.service.resolve_media_path(created["asset_ref"])
        self.assertTrue(asset_path.is_file())
        task_id = created["task"]["id"]

        status, _, _ = _http_call(
            f"{self.base}/api/attempts",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"task_id": task_id, "mode": "first_practice", "response": {"gap": "window"}}).encode("utf-8"),
        )
        self.assertEqual(status, 201)

        # Non-cascade delete should return 409 because tasks reference the clip
        status, _, _ = _http_call(f"{self.base}/api/clips/local_tmp_clip", method="DELETE")
        self.assertEqual(status, 409)

        # Cascade delete cleans DB rows and imported file
        status, _, _ = _http_call(f"{self.base}/api/clips/local_tmp_clip?cascade=true", method="DELETE")
        self.assertEqual(status, 204)
        self.assertIsNone(self.service.get_clip("local_tmp_clip"))
        self.assertIsNone(self.service.get_task(task_id))
        self.assertEqual(self.service.list_attempts(task_id=task_id), [])
        self.assertFalse(asset_path.exists())

    def test_four_stage_e2e_strict_transfer_vs_recovery_roundtrip(self):
        # 1. Load 20-min session plan for core_connected
        status, _, body = _http_call(f"{self.base}/api/session-plan?pack_id=core_connected")
        self.assertEqual(status, 200)
        plan = json.loads(body)
        self.assertEqual(len(plan["stages"]), 4)
        tasks_by_id = {task["id"]: task for task in plan["tasks"]}

        # 2. Stage 2 blind first_practice (primary voice, NOT eligible for strict transfer)
        blind_task = tasks_by_id[plan["stages"]["stage_2_blind"]["task_ids"][0]]
        blind_answers = {item["id"]: item["answer"] for item in blind_task["items"]}
        status, _, body = _http_call(
            f"{self.base}/api/attempts",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({
                "task_id": blind_task["id"],
                "task_version": blind_task["version"],
                "mode": "first_practice",
                "response": blind_answers,
                "playback": {
                    "speeds_used": [1.0],
                    "captions_exposed": False,
                    "hints_exposed": False,
                    "hints_exposed_count": 0,
                    "completed_full_first_play": True,
                    "play_count": 1,
                    "markers_ms": [2400],
                },
                "markers": [2400],
            }).encode("utf-8"),
        )
        self.assertEqual(status, 201)
        blind_attempt = json.loads(body)
        self.assertFalse(blind_attempt["strict_transfer_eligible"])
        self.assertIn("ineligible_mode", blind_attempt["strict_ineligible_reasons"])

        # 3. Stage 3 same_clip_recovery (counted in same_clip_recovery ONLY, NOT strict transfer)
        status, _, body = _http_call(
            f"{self.base}/api/attempts",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({
                "task_id": blind_task["id"],
                "task_version": blind_task["version"],
                "mode": "same_clip_recovery",
                "response": blind_answers,
                "playback": {
                    "speeds_used": [0.85, 1.0],
                    "captions_exposed": False,
                    "hints_exposed": True,
                    "hints_exposed_count": 2,
                    "completed_full_first_play": True,
                    "play_count": 3,
                },
            }).encode("utf-8"),
        )
        self.assertEqual(status, 201)
        recovery_attempt = json.loads(body)
        self.assertFalse(recovery_attempt["strict_transfer_eligible"])

        # 4. Stage 4 next_day_transfer (holdout speaker, 1.0x, no captions, no hints, full first play -> STRICT!)
        holdout_task = tasks_by_id[plan["stages"]["stage_4_holdout"]["task_ids"][0]]
        holdout_answers = {item["id"]: item["answer"] for item in holdout_task["items"]}
        status, _, body = _http_call(
            f"{self.base}/api/attempts",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({
                "task_id": holdout_task["id"],
                "task_version": holdout_task["version"],
                "mode": "next_day_transfer",
                "response": holdout_answers,
                "playback": {
                    "speeds_used": [1.0],
                    "captions_exposed": False,
                    "hints_exposed": False,
                    "hints_exposed_count": 0,
                    "completed_full_first_play": True,
                    "play_count": 1,
                },
            }).encode("utf-8"),
        )
        self.assertEqual(status, 201)
        holdout_attempt = json.loads(body)
        self.assertTrue(holdout_attempt["strict_transfer_eligible"])
        self.assertTrue(holdout_attempt["passed"])

        # Verify stats strictly separate strict_transfer (1/1) and same_clip_recovery (1/1)
        status, _, body = _http_call(f"{self.base}/api/stats")
        self.assertEqual(status, 200)
        stats = json.loads(body)
        self.assertEqual(stats["summary"]["overall_strict_transfer"]["display"], "1/1")
        self.assertEqual(stats["summary"]["overall_same_clip_recovery"]["display"], "1/1")
        self.assertEqual(stats["skill_lines"]["语流识别"]["strict_transfer"]["display"], "1/1")
        self.assertEqual(stats["skill_lines"]["跨口音与声场适应"]["strict_transfer"]["display"], "1/1")


class FrontendAssetComplianceTests(unittest.TestCase):
    def test_js_syntax_zero_external_urls_and_reduced_motion(self):
        expected = {"index.html", "favicon.svg", "styles.css", "l0_svgs.js", "app.js", "manifest.webmanifest", "sw.js"}
        actual = {p.name for p in STATIC_DIR.iterdir()}
        self.assertEqual(actual, expected)

        for path in STATIC_DIR.iterdir():
            text = path.read_text(encoding="utf-8")
            # Allow only the standard SVG XML namespace URI; forbid any external CDN/font/script URL
            sanitized = text.replace("http://www.w3.org/2000/svg", "")
            self.assertIsNone(
                re.search(r"https?://|@import", sanitized, re.IGNORECASE),
                f"{path.name} 不得包含外部 URL 或 @import",
            )
            if path.suffix == ".js":
                res = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, f"node --check {path.name} 失败: {res.stderr}")

        css_text = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIn("@media (prefers-reduced-motion: reduce)", css_text)

        class AssetCollector(HTMLParser):
            def __init__(self):
                super().__init__()
                self.refs = set()

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                for key in ("href", "src"):
                    if key in attr_map:
                        self.refs.add(attr_map[key])

        collector = AssetCollector()
        collector.feed((STATIC_DIR / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(collector.refs, {"/favicon.svg", "/styles.css", "/l0_svgs.js", "/app.js", "/manifest.webmanifest"})
