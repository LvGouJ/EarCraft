import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from earcraft.config import resolve_runtime_paths
from earcraft.network import pick_available_port

ROOT = Path(__file__).resolve().parents[1]


class DesktopPortableTests(unittest.TestCase):
    def temporary(self):
        return Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))

    def occupied(self):
        listener = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        return listener.getsockname()[1]

    def test_available_port_skips_real_listener_and_ephemeral_fallback(self):
        port = self.occupied()
        self.assertEqual(pick_available_port("127.0.0.1", 0), 0)
        selected = pick_available_port("127.0.0.1", port)
        self.assertNotEqual(selected, port)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", selected))
        selected = pick_available_port("127.0.0.1", port, max_attempts=1)
        self.assertNotEqual(selected, port)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", selected))

    def test_source_runtime_paths(self):
        paths = resolve_runtime_paths(frozen=False, executable="ignored")
        self.assertEqual(paths, dict(project_root=ROOT, data_dir=ROOT / "data",
                                     media_dir=ROOT / "media", static_dir=ROOT / "static"))

    def test_frozen_writable_paths_and_bundled_static(self):
        root = self.temporary()
        bundle = root / "_internal"
        (bundle / "static").mkdir(parents=True)
        paths = resolve_runtime_paths(frozen=True, executable=root / "EarCraft.exe", meipass=bundle)
        self.assertEqual(paths["project_root"], root)
        self.assertEqual(paths["static_dir"], bundle / "static")
        (root / "static").mkdir()
        self.assertEqual(resolve_runtime_paths(frozen=True, executable=root / "EarCraft.exe",
                                              meipass=bundle)["static_dir"], root / "static")

    def test_frozen_readonly_fallback_copies_resources_and_preserves_existing(self):
        root = self.temporary()
        exe = root / "readonly"
        bundle = root / "bundle"
        (exe / "static").mkdir(parents=True)
        (bundle / "media" / "demo").mkdir(parents=True)
        (bundle / "media" / "demo" / "sample.wav").write_bytes(b"audio")
        (bundle / "data").mkdir()
        source_db = bundle / "data" / "earcraft.sqlite3"
        with closing(sqlite3.connect(source_db)) as db:
            db.execute("CREATE TABLE example (value TEXT)")
            db.execute("INSERT INTO example VALUES ('initial')")
            db.commit()
        with patch("earcraft.config._directory_writable", return_value=False):
            paths = resolve_runtime_paths(frozen=True, executable=exe / "EarCraft.exe",
                                          meipass=bundle, localappdata=root / "appdata")
            self.assertEqual(paths["project_root"], root / "appdata" / "EarCraft")
            self.assertEqual(paths["static_dir"], exe / "static")
            audio = paths["media_dir"] / "demo" / "sample.wav"
            self.assertEqual(audio.read_bytes(), b"audio")
            db_path = paths["data_dir"] / "earcraft.sqlite3"
            with closing(sqlite3.connect(db_path)) as db:
                self.assertEqual(db.execute("SELECT value FROM example").fetchone()[0], "initial")
                db.execute("UPDATE example SET value='personal'")
                db.commit()
            audio.write_bytes(b"personal")
            resolve_runtime_paths(frozen=True, executable=exe / "EarCraft.exe", meipass=bundle,
                                  localappdata=root / "appdata")
            self.assertEqual(audio.read_bytes(), b"personal")
            with closing(sqlite3.connect(db_path)) as db:
                self.assertEqual(db.execute("SELECT value FROM example").fetchone()[0], "personal")

    def test_stage_only_clean_catalog_and_helpers(self):
        output = self.temporary() / "stage"
        completed = subprocess.run(
            [sys.executable, "-B", "scripts/build_windows_exe.py", "--stage-only", str(output)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(completed.returncode, 0, msg=f"{completed.stdout}\n{completed.stderr}")
        with closing(sqlite3.connect(output / "data" / "earcraft.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM clips").fetchone()[0], 14)
            self.assertEqual(db.execute("SELECT count(*) FROM review_attempts").fetchone()[0], 0)
            for table in ("listening_points", "tasks"):
                self.assertGreater(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(len(list((output / "static").iterdir())), 7)
        self.assertTrue((output / "media" / "real" / "ami" / "EN2002a_ihm.wav").is_file())
        self.assertTrue((output / "media" / "demo").is_dir())
        self.assertEqual((output / "启动局域网扫码版.bat").read_bytes(),
                         '@echo off\r\nchcp 65001 >nul\r\n"%~dp0EarCraft.exe" --lan\r\n'.encode("utf-8"))
        self.assertIn("免装 Python", (output / "使用说明.txt").read_text(encoding="utf-8"))
        self.assertFalse(list((output / "data").glob("*-wal")))
        self.assertFalse(list((output / "data").glob("*-shm")))

    def test_subprocess_fallback_and_strict_port(self):
        port = self.occupied()
        folder = self.temporary()
        environment = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        command = [sys.executable, "-B", "server.py", "--engine", "stdlib", "--no-browser", "--port", str(port)]
        with (folder / "server.log").open("wb") as log:
            process = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=log, stderr=log)
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    self.assertIsNone(process.poll(), (folder / "server.log").read_text(encoding="utf-8"))
                    output = (folder / "server.log").read_text(encoding="utf-8")
                    match = re.search(r"http://127\.0\.0\.1:(\d+)/", output)
                    if match:
                        selected = int(match[1])
                        self.assertNotEqual(selected, port)
                        try:
                            with opener.open(f"http://127.0.0.1:{selected}/api/health", timeout=1) as response:
                                self.assertEqual(json.load(response)["status"], "ok")
                            break
                        except OSError:
                            pass
                    time.sleep(0.1)
                else:
                    self.fail("Server did not become healthy")
                self.assertIn("已自动切换至空闲端口", output)
            finally:
                process.terminate()
                process.wait(timeout=10)
        strict = subprocess.run(command + ["--strict-port"], cwd=ROOT, env=environment,
                                capture_output=True, timeout=10)
        self.assertEqual(strict.returncode, 1)
        self.assertIn("已被占用", strict.stderr.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
