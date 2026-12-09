import hashlib
import json
import re
import socket
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from earcraft.api import EarCraftService
from earcraft.config import DEFAULT_HOST, PROJECT_ROOT, STATIC_DIR
from earcraft.network import _qr_matrix, detect_lan_ipv4_addresses, is_private_or_loopback_host, render_qr_svg
from earcraft.web_app import FileSlice, create_stdlib_server, dispatch_request


class NetworkAndQRTests(unittest.TestCase):
    def test_private_and_loopback_hosts(self):
        for host in ("localhost", "127.0.0.1", "::1", "10.0.0.1", "172.16.0.1", "172.31.255.254", "192.168.1.5"):
            with self.subTest(host=host):
                self.assertTrue(is_private_or_loopback_host(host))
        for host in (None, "", "bad", "8.8.8.8", "169.254.1.5", "0.0.0.0", "224.0.0.1", "172.32.0.1",
                     "192.0.0.1", "198.18.0.1", "127.0.0.2", "fc00::1", "192.168.1.2:80", "192.168.01.2"):
            with self.subTest(host=host):
                self.assertFalse(is_private_or_loopback_host(host))

    def test_discovery_route_first_deduplicated_and_offline_fallback(self):
        rows = [(socket.AF_INET, 0, 0, "", (ip, 0)) for ip in
                ("192.168.1.4", "10.0.0.2", "192.168.1.4", "169.254.1.2", "8.8.8.8", "127.0.0.1")]
        with patch("earcraft.network.socket.socket") as factory, patch("earcraft.network.socket.getaddrinfo", return_value=rows):
            probe = factory.return_value.__enter__.return_value
            probe.getsockname.return_value = ("10.0.0.2", 1234)
            self.assertEqual(detect_lan_ipv4_addresses(), ["10.0.0.2", "192.168.1.4"])
            probe.connect.assert_called_once()
            probe.send.assert_not_called()
            probe.sendto.assert_not_called()
        with patch("earcraft.network.socket.socket", side_effect=OSError), patch(
            "earcraft.network.socket.getaddrinfo", return_value=rows
        ):
            self.assertEqual(detect_lan_ipv4_addresses(), ["192.168.1.4", "10.0.0.2"])
        with patch("earcraft.network.socket.socket", side_effect=OSError), patch(
            "earcraft.network.socket.getaddrinfo", side_effect=OSError
        ):
            self.assertEqual(detect_lan_ipv4_addresses(), [])

    def test_qr_matrix_versions_and_svg(self):
        # These byte-mode L/mask-0 fixtures were independently decoded with OpenCV.
        # No decoder or other third-party package is needed to run this test.
        fixtures = [
            ("Hello", 21, "8673ca1800777cdd50fe65b068572c9a7607f281328bf5daa55955200d29cd6c"),
            ("http://192.168.1.5:8765/", 25, "072ae32ceb1515aea5fdefb36b2d92c43de602325ba441a5bd555d7f0d2194b3"),
            ("http://192.168.100.100:65535/" + "a" * 20, 29, "140a3bd2e5f475273a595e7be6595e025cdb20380c028341d0258230dcede396"),
            ("a" * 78, 33, "4b7866d9a0dcfb102388d41cd8e333d6ac308943d8bf30535317ca3c8b913de4"),
        ]
        for text, size, digest in fixtures:
            with self.subTest(size=size):
                matrix = _qr_matrix(text)
                self.assertEqual(len(matrix), size)
                self.assertEqual(hashlib.sha256(bytes(v for row in matrix for v in row)).hexdigest(), digest)
                for ox, oy in ((0, 0), (size - 7, 0), (0, size - 7)):
                    for y in range(7):
                        for x in range(7):
                            self.assertEqual(matrix[oy + y][ox + x], max(abs(x - 3), abs(y - 3)) != 2)
                for i in range(8, size - 8):
                    self.assertEqual(matrix[6][i], i % 2 == 0)
                    self.assertEqual(matrix[i][6], i % 2 == 0)
                self.assertTrue(matrix[size - 8][8])
                svg = render_qr_svg(text)
                self.assertTrue(svg.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="'))
                root = ET.fromstring(svg)
                self.assertEqual(root.attrib["viewBox"], f"0 0 {size + 8} {size + 8}")
                self.assertEqual(root.attrib["role"], "img")
                self.assertEqual(root.attrib["aria-label"], "局域网访问二维码")
                modules = {(int(x) - 4, int(y) - 4) for x, y in
                           re.findall(r"M(\d+),(\d+)h1v1h-1z", root[1].attrib["d"])}
                self.assertEqual(modules, {(x, y) for y, row in enumerate(matrix) for x, dark in enumerate(row) if dark})
        with self.assertRaises(ValueError):
            render_qr_svg("a" * 79)
        with self.assertRaises(ValueError):
            render_qr_svg("中" * 27)


class MobileLANServiceTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(dir=PROJECT_ROOT)))
        self.service = EarCraftService(temp / "test.sqlite3", temp / "media", STATIC_DIR)
        self.addCleanup(self.service.db.close)

    def test_binding_requires_explicit_lan(self):
        with self.assertRaisesRegex(ValueError, "仅允许绑定 127.0.0.1"):
            create_stdlib_server(self.service, "0.0.0.0", 0)
        with create_stdlib_server(self.service, "0.0.0.0", 0, allow_lan=True) as server:
            self.assertGreater(server.server_port, 0)
        with create_stdlib_server(self.service, DEFAULT_HOST, 0) as server:
            self.assertGreater(server.server_port, 0)
        for host in ("8.8.8.8", "169.254.1.1", "example.org"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                create_stdlib_server(self.service, host, 0, allow_lan=True)

    def test_origin_private_same_host_and_cross_site(self):
        self.service.configure_network(allow_lan=True, bind_host="0.0.0.0")
        for index, (origin, host, expected) in enumerate((
            ("http://192.168.1.5:8765", "192.168.1.5:8765", 201),
            ("http://10.0.0.2:8765", "10.0.0.2:8765", 201),
            ("http://192.168.1.6:8765", "192.168.1.5:8765", 403),
            ("https://evil.example", "192.168.1.5:8765", 403),
            ("http://8.8.8.8", "8.8.8.8", 403),
            ("null", "192.168.1.5:8765", 403),
            ("http://[", "192.168.1.5:8765", 403),
            ("http://169.254.1.2", "169.254.1.2", 403),
            ("http://localhost:8765", "127.0.0.1:8765", 201),
        )):
            with self.subTest(origin=origin):
                result = dispatch_request(self.service, "POST", "/api/clips", {
                    "origin": origin, "host": host, "content-type": "application/json",
                }, json.dumps({"id": f"lan-{index}", "title": "LAN"}).encode())
                self.assertEqual(result.status, expected, result.body)
        self.service.configure_network()
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            result = dispatch_request(self.service, method, "/api/clips", {
                "origin": "http://192.168.1.5:8765", "host": "192.168.1.5:8765",
            })
            self.assertEqual(result.status, 403)

    def test_network_info_default_lan_and_no_address(self):
        result = dispatch_request(self.service, "GET", "/api/network-info", {})
        self.assertEqual(result.status, 200)
        info = json.loads(result.body)
        self.assertFalse(info["lan_enabled"])
        self.assertEqual(info["urls"], [])
        self.assertEqual(info["qr_svg"], "")
        self.assertIn("--lan", info["enable_hint"])
        self.service.configure_network(allow_lan=True, bind_host="192.168.1.5", port=9000)
        with patch("earcraft.api.detect_lan_ipv4_addresses", return_value=["10.0.0.2", "192.168.1.5"]):
            info = self.service.network_info()
        self.assertTrue(info["lan_enabled"])
        self.assertEqual(info["urls"], ["http://192.168.1.5:9000/", "http://10.0.0.2:9000/"])
        self.assertEqual(info["primary_url"], info["urls"][0])
        self.assertEqual(info["qr_svg"], render_qr_svg(info["primary_url"]))
        self.assertEqual(info["adb_reverse_hint"], "adb reverse tcp:9000 tcp:9000")
        self.service.configure_network(allow_lan=True, bind_host="0.0.0.0", port=9000)
        with patch("earcraft.api.detect_lan_ipv4_addresses", return_value=[]):
            info = self.service.network_info()
        self.assertEqual(info["urls"], [])
        self.assertEqual(info["primary_url"], "http://127.0.0.1:9000/")
        self.assertIn("未检测到", info["enable_hint"])

    def test_manifest_and_worker_serving(self):
        for path, mime in (("/manifest.webmanifest", "application/manifest+json; charset=utf-8"),
                           ("/sw.js", "text/javascript; charset=utf-8")):
            result = dispatch_request(self.service, "GET", path, {})
            self.assertEqual(result.status, 200)
            self.assertEqual(result.headers["Content-Type"], mime)
            self.assertIsInstance(result.body, FileSlice)
            body = b"".join(result.body.chunks()).decode("utf-8")
            if path.endswith("webmanifest"):
                manifest = json.loads(body)
                self.assertEqual(manifest["start_url"], "/")
                self.assertEqual(manifest["display"], "standalone")

    def test_worker_fetch_exclusions_and_offline_shell(self):
        # Execute the real worker with browser primitives mocked in Node.
        script = r'''
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const handlers = {}, writes = [], reads = [];
let offline = false, status = 200;
const cached = {cached: true};
const context = {
  URL, self: {location: {origin: "http://local"}, addEventListener: (name, fn) => handlers[name] = fn},
  caches: {open: async () => ({put: async (req) => writes.push(req.url), match: async (req) => {reads.push(req.url); return cached;}})},
  fetch: async () => {if (offline) throw Error("offline"); return {status, type: "basic", clone: () => ({})};},
};
vm.runInNewContext(fs.readFileSync("static/sw.js", "utf8"), context);
async function request(path, method = "GET", range = false) {
  let response;
  handlers.fetch({request: {url: "http://local" + path, method, headers: {has: () => range}}, respondWith: (p) => response = p});
  return response;
}
(async () => {
  for (const path of ["/api/health", "/media/audio.wav", "/other"]) assert.equal(await request(path), undefined);
  for (const method of ["POST", "PUT", "PATCH", "DELETE"]) assert.equal(await request("/app.js", method), undefined);
  assert.equal(await request("/app.js", "GET", true), undefined);
  assert.equal((await request("/app.js")).status, 200);
  assert.equal(writes.length, 1);
  status = 206;
  assert.equal((await request("/app.js")).status, 206);
  assert.equal(writes.length, 1);
  offline = true;
  assert.equal(await request("/app.js"), cached);
  assert.equal(reads.length, 1);
})().catch((error) => {console.error(error); process.exitCode = 1;});
'''
        result = subprocess.run(["node", "-e", script], cwd=PROJECT_ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
