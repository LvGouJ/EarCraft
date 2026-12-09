import asyncio
import base64
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from earcraft.api import APIError, EarCraftService, parse_byte_range
from earcraft.importer import (
    apply_offset_and_edits, generate_draft_transcript, parse_srt, parse_subtitles,
    parse_vtt, probe_local_media_tools,
)
from earcraft.web_app import create_starlette_app, create_stdlib_server

SRT = (
    "\ufeff1\r\n00:00:00,110 --> 00:00:01,251\r\nAlice: Hello\r\n\r\n"
    "2\r\n00:00:00,850 --> 00:00:02,020\r\nBob: Hi"
)
VTT = """WEBVTT - demo
Kind: captions

NOTE example
ignored

cue-1
00:00.112 --> 00:01.251 align:start
<v Alice>Hello &amp; goodbye</v>

00:00:00.850 --> 00:00:02.020
<v Bob><b>Hi</b></v>
"""


class SubtitleTests(unittest.TestCase):
    def test_srt_and_vtt_preserve_speakers_and_overlaps(self):
        for source, parser, first in [(SRT, parse_srt, 110), (VTT, parse_vtt, 112)]:
            with self.subTest(parser=parser.__name__):
                turns = parser(source)
                self.assertEqual([(turn["start_ms"], turn["end_ms"]) for turn in turns],
                                 [(first, 1251), (850, 2020)])
                self.assertEqual([turn["speaker_name"] for turn in turns], ["Alice", "Bob"])
                self.assertEqual([turn["speaker_id"] for turn in turns], ["alice", "bob"])
                self.assertEqual([turn["text_status"] for turn in turns], ["verified", "verified"])
                self.assertEqual(turns[1]["text"], "Hi")
        self.assertEqual(parse_subtitles(VTT)[0]["text"], "Hello & goodbye")
        self.assertEqual(parse_subtitles(VTT, "captions.VTT"), parse_vtt(VTT))
        self.assertEqual(parse_subtitles(SRT, "captions.srt"), parse_srt(SRT))
        self.assertEqual(len(parse_vtt("WEBVTT\n\n00:00.020 --> 00:01.000\n<v A>One<v B>Two")), 2)
        with self.assertRaises(ValueError):
            parse_srt("1\n00:00:02,000 --> 00:00:01,000\nhello")

    def test_offset_and_absolute_per_turn_edits(self):
        originals = parse_srt(SRT)
        modified = apply_offset_and_edits(originals, -200, [
            {"turn_id": "turn-2", "start_ms": 700, "end_ms": 1950, "text": "Hello",
             "speaker": {"name": "Robert", "id": "speaker-b"}, "text_status": "draft"},
        ])
        self.assertEqual((modified[0]["start_ms"], modified[0]["end_ms"]), (0, 1051))
        self.assertEqual((modified[1]["start_ms"], modified[1]["end_ms"]), (700, 1950))
        self.assertEqual(modified[1]["speaker_name"], "Robert")
        self.assertEqual(modified[1]["speaker_id"], "speaker-b")
        self.assertEqual(modified[1]["text"], "Hello")
        self.assertEqual(modified[1]["text_status"], "draft")
        self.assertEqual(apply_offset_and_edits(originals, 250)[0]["start_ms"], 360)
        self.assertEqual(originals[1]["speaker_name"], "Bob")
        self.assertEqual(originals[0]["start_ms"], 110)
        with self.assertRaises(ValueError):
            apply_offset_and_edits(originals, edits={"turn-1": {"start_ms": 2000}})
        with self.assertRaises(ValueError):
            apply_offset_and_edits(originals, edits={"missing": {"text": "unknown"}})

    @patch("earcraft.importer.shutil.which", return_value=None)
    def test_missing_local_tools_degrade(self, _):
        tools = probe_local_media_tools()
        for name in ("ffmpeg", "whisper_cpp", "system_speech"):
            self.assertFalse(tools[name]["available"])
            self.assertTrue(tools[name]["reason"])
        self.assertFalse(tools["system_speech"]["tts_available"])
        draft = generate_draft_transcript("missing.wav")
        self.assertFalse(draft["available"])
        self.assertIn("SRT/VTT", draft["reason"])


class RangeAndUploadTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent))
        self.root = Path(directory)
        self.service = EarCraftService(":memory:", self.root / "media", self.root / "static")
        self.addCleanup(self.service.db.close)
        self.service.media_dir.mkdir()
        self.audio = b"\0\r\n\x80\xfe\xff\x07\x08\x09\x10"
        (self.service.media_dir / "test.wav").write_bytes(self.audio)

    def test_byte_range_boundaries(self):
        self.assertEqual(parse_byte_range(None, 0), {"status": 200, "start": 0, "end": -1, "length": 0})
        for header, start, end in [
            ("bytes=0-0", 0, 0), ("bytes=2-4", 2, 4), ("bytes=9-", 9, 9),
            ("bytes=-3", 7, 9), ("bytes=-90", 0, 9), ("bytes=3-99", 3, 9),
            ("bytes=3-" + "9" * 5000, 3, 9),
        ]:
            with self.subTest(header=header[:30]):
                result = parse_byte_range(header, 10)
                self.assertEqual((result["status"], result["start"], result["end"], result["length"]),
                                 (206, start, end, end - start + 1))
                self.assertEqual(result["content_range"], f"bytes {start}-{end}/10")
        for header in ("", "bytes=10-", "bytes=4-3", "bytes=-0", "items=0-1",
                       "bytes=0-1,2-3", "bytes=-", "bytes=+1-2", "bytes=１-２"):
            with self.subTest(header=header):
                self.assertEqual(parse_byte_range(header, 10)["status"], 416)
        self.assertEqual(parse_byte_range("bytes=0-", 0)["content_range"], "bytes */0")

    def test_json_media_import_and_traversal_rejection(self):
        media = {"filename": "取样.wav", "base64": base64.b64encode(self.audio).decode("ascii")}
        payload = {"clip": {"id": "c"}, "media": media, "subtitles": {"text": SRT}}
        clip = self.service.import_commit(payload)
        self.assertTrue(clip["asset_ref"].startswith("imports/"))
        self.assertEqual(clip["end_ms"], 2020)
        self.assertEqual(self.service.resolve_media_path(clip["asset_ref"]).read_bytes(), self.audio)
        for name in ("../escape.wav", "%2e%2e%2fescape.wav", "a\\escape.wav",
                     "C:escape.wav", "C:/escape.wav", "NUL.wav", "/escape.wav"):
            with self.subTest(filename=name), self.assertRaises(APIError):
                self.service.import_commit({"media": media | {"filename": name}})
        for resolve in (self.service.resolve_media_path, self.service.resolve_static_path):
            with self.assertRaises(APIError):
                resolve("%2e%2e/test.wav")
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.import_commit(payload)
        self.assertEqual(len(list((self.service.media_dir / "imports").iterdir())), 1)

    def _check_http(self, request):
        for method, header, code, result_range, length, body in [
            ("GET", None, 200, None, "10", self.audio),
            ("GET", "bytes=2-4", 206, "bytes 2-4/10", "3", self.audio[2:5]),
            ("GET", "bytes=-2", 206, "bytes 8-9/10", "2", self.audio[-2:]),
            ("HEAD", "bytes=2-", 206, "bytes 2-9/10", "8", b""),
            ("GET", "bytes=10-", 416, "bytes */10", "0", b""),
        ]:
            with self.subTest(method=method, header=header):
                status, headers, content = request(method, "/media/test.wav", headers={"Range": header} if header else {})
                self.assertEqual((status, headers.get("content-range"), headers["content-length"], content),
                                 (code, result_range, length, body))
                self.assertEqual(headers["accept-ranges"], "bytes")
        self.assertEqual(request("GET", "/media/%2e%2e/test.wav")[0], 400)
        content_type = "multipart/form-data; boundary=earcraft-boundary"
        payload = (
            b'--earcraft-boundary\r\nContent-Disposition: form-data; name="payload"\r\n\r\n'
            b'{"clip":{"id":"multi","pack_id":"pack"}}\r\n'
            b'--earcraft-boundary\r\nContent-Disposition: form-data; name="media"; filename="test.wav"\r\n'
            b'Content-Type: audio/wav\r\n\r\n' + self.audio + b'\r\n--earcraft-boundary--\r\n'
        )
        status, _, result = request("POST", "/api/import/commit", payload, {"Content-Type": content_type})
        self.assertEqual(status, 201, result)
        asset = json.loads(result)["asset_ref"]
        self.assertEqual(request("GET", f"/media/{asset}")[2], self.audio)
        self.assertEqual(request("GET", "/api/session-plan?pack_id=pack")[0], 200)
        escaping = payload.replace(b'filename="test.wav"', b'filename="../escape.wav"')
        self.assertEqual(request("POST", "/api/import/commit", escaping, {"Content-Type": content_type})[0], 400)

    def test_stdlib_http(self):
        with self.assertRaises(ValueError):
            create_stdlib_server(self.service, "0.0.0.0", 0)
        server = create_stdlib_server(self.service, "127.0.0.1", 0)
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

        def request(method, path, body=None, headers=None):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(method, path, body, headers or {})
                response = conn.getresponse()
                return response.status, {name.lower(): value for name, value in response.getheaders()}, response.read()
            finally:
                conn.close()

        self._check_http(request)

    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ("starlette", "httpx")),
                         "Starlette 和 httpx 是可选依赖")
    def test_starlette_http(self):
        import httpx

        transport = httpx.ASGITransport(app=create_starlette_app(self.service))

        async def send(method, path, body, headers):
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                response = await client.request(method, path, content=body, headers=headers)
                return response.status_code, response.headers, response.content

        def request(method, path, body=None, headers=None):
            return asyncio.run(send(method, path, body, headers))

        self._check_http(request)
