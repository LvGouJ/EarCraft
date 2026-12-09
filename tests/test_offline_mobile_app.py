import json
import subprocess
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from earcraft.api import EarCraftService
from earcraft.config import PROJECT_ROOT
from earcraft.seed import PACK_METADATA

ENGINE = PROJECT_ROOT / "apps/shared/offline_engine.js"
HARMONY = PROJECT_ROOT / "apps/harmonyos"
ANDROID = PROJECT_ROOT / "apps/android"
BUNDLES = (
    HARMONY / "entry/src/main/resources/rawfile/web",
    ANDROID / "app/src/main/assets/web",
)


class BundleHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = set()
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.refs.update(values[key] for key in ("src", "href") if key in values)
        if tag == "script":
            self.scripts.append(values["src"])


class OfflineMobileAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory(prefix=".earcraft-mobile-test-", dir=PROJECT_ROOT)
        cls.addClassCleanup(temp.cleanup)
        cls.bundle = Path(temp.name) / "web"
        result = subprocess.run(
            [sys.executable, "-B", "scripts/build_mobile_bundle.py",
             "--target", "android", "--output", str(cls.bundle)],
            cwd=PROJECT_ROOT, check=True, capture_output=True, encoding="utf-8",
        )
        cls.build_output = result.stdout
        cls.seed_path = cls.bundle / "bundle_seed.json"
        cls.seed = json.loads(cls.seed_path.read_text(encoding="utf-8"))

    def test_bundle_and_native_projects(self):
        self.assertEqual(set(self.seed), {"clips", "tasks", "listening_points", "pack_metadata"})
        self.assertEqual(self.seed["pack_metadata"], PACK_METADATA)
        self.assertEqual(len({clip["pack_id"] for clip in self.seed["clips"]}), 5)
        html = BundleHTML()
        html.feed((self.bundle / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(html.refs, {"./favicon.svg", "./styles.css", "./l0_svgs.js",
                                     "./offline_engine.js", "./app.js"})
        self.assertEqual(html.scripts, ["./l0_svgs.js", "./offline_engine.js", "./app.js"])
        media = {Path("media") / clip["asset_ref"] for clip in self.seed["clips"] if clip["asset_ref"]}
        self.assertTrue(any(path.parts[1] == "demo" for path in media))
        self.assertTrue(any(path.parts[1] == "real" for path in media))
        for path in media:
            self.assertEqual((self.bundle / path).read_bytes(), (PROJECT_ROOT / path).read_bytes())
        paths = {path.relative_to(self.bundle) for path in self.bundle.rglob("*") if path.is_file()}
        self.assertIn(f"{len(paths)} files", self.build_output)
        self.assertIn(f"{sum((self.bundle / path).stat().st_size for path in paths):,} bytes", self.build_output)
        for bundle in BUNDLES:
            with self.subTest(bundle=bundle):
                self.assertEqual({path.relative_to(bundle) for path in bundle.rglob("*") if path.is_file()}, paths)
                for path in paths:
                    self.assertEqual((bundle / path).read_bytes(), (self.bundle / path).read_bytes(), str(path))

        for root, files in (
            (HARMONY, ("AppScope/app.json5", "AppScope/resources/base/element/string.json",
                       "AppScope/resources/base/media/app_icon.svg", "build-profile.json5", "hvigorfile.ts",
                       "oh-package.json5", "hvigor/hvigor-config.json5", "entry/build-profile.json5",
                       "entry/hvigorfile.ts", "entry/oh-package.json5", "entry/src/main/module.json5",
                       "entry/src/main/resources/base/profile/main_pages.json",
                       "entry/src/main/resources/base/element/string.json",
                       "entry/src/main/resources/base/media/icon.svg",
                       "entry/src/main/ets/entryability/EntryAbility.ets", "BUILD_HARMONYOS.md")),
            (ANDROID, ("settings.gradle.kts", "build.gradle.kts", "gradle.properties",
                       "app/build.gradle.kts", "app/src/main/res/values/strings.xml",
                       "app/src/main/res/mipmap-anydpi/ic_launcher.xml", "BUILD_ANDROID.md")),
        ):
            for path in files:
                self.assertTrue((root / path).is_file(), str(root / path))
        module = json.loads((HARMONY / "entry/src/main/module.json5").read_text(encoding="utf-8"))["module"]
        self.assertEqual(module["deviceTypes"], ["tablet", "phone", "2in1"])
        self.assertNotIn("ohos.permission.INTERNET", json.dumps(module))
        profile = json.loads((HARMONY / "build-profile.json5").read_text(encoding="utf-8"))
        self.assertEqual(profile["app"]["products"][0]["compatibleSdkVersion"], "5.0.0(12)")
        manifest = ElementTree.parse(ANDROID / "app/src/main/AndroidManifest.xml")
        self.assertFalse(manifest.getroot().findall("uses-permission"))
        activity = manifest.getroot().find("./application/activity")
        self.assertIn("orientation", activity.attrib["{http://schemas.android.com/apk/res/android}configChanges"])
        workflow = (PROJECT_ROOT / ".github/workflows/build-android-apk.yml").read_text(encoding="utf-8")
        self.assertLess(workflow.index("build_mobile_bundle.py --target android"), workflow.index("assembleDebug"))
        self.assertIn("actions/upload-artifact@v4", workflow)
        for path, markers in (
            (HARMONY / "entry/src/main/ets/pages/Index.ets",
             ("onInterceptRequest", "DocumentViewPicker", "handleFileList([])", "ArrayBuffer")),
            (ANDROID / "app/src/main/java/com/earcraft/listening/MainActivity.kt",
             ("shouldInterceptRequest", "ActivityResultContracts.OpenDocument", "onBackPressedDispatcher")),
        ):
            source = path.read_text(encoding="utf-8")
            for marker in (*markers, "https://earcraft.local", "206", "416",
                           "Accept-Ranges", "Content-Range", "Content-Length"):
                self.assertIn(marker, source, str(path))

    def test_js_syntax_and_no_external_urls(self):
        result = subprocess.run(["node", "--check", str(ENGINE)], capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(ENGINE.read_text(encoding="utf-8"), r"(?i)https?://|@import")

    def test_node_roundtrip_matches_desktop(self):
        desktop = EarCraftService(":memory:", PROJECT_ROOT / "media", PROJECT_ROOT / "static")
        self.addCleanup(desktop.db.close)
        with desktop.db.transaction():
            for table, write in (("clips", desktop.db.create_clip), ("listening_points", desktop.db.create_point),
                                 ("tasks", desktop.db.create_task)):
                for row in self.seed[table]:
                    write(row)
        packs = desktop.list_packs()
        plans = {pack["id"]: desktop.session_plan(pack["id"]) for pack in packs}
        self.assertEqual(set(plans), {"l0_actions", "core_connected", "adv_meeting",
                                     "real_librispeech_core", "real_ami_meeting"})
        playback = dict(speed=1, speeds_used=[1], captions_exposed=False, hints_exposed_count=0,
                        hints_exposed=False, completed_full_first_play=True, play_count=1)

        def answers(task):
            response = {}
            for item in task["items"]:
                for field in ("accepted_answers", "answers", "answer", "correct_answer", "correct_option_id", "expected"):
                    if field in item:
                        value = item[field]
                        if field in ("accepted_answers", "answers") and isinstance(value, list):
                            value = value[0]
                        if item.get("response_type", item.get("type", task["response_type"])) in (
                            "transcript_gap", "minimal_pair_dictation"
                        ) and isinstance(value, str):
                            value = " " + value.upper() + "！？  "
                        response[item["id"]] = value
                        break
            return response

        steps = []

        def attempt(task_id, mode, response=None, **changed_playback):
            task = desktop.get_task(task_id)
            request = dict(id=f"attempt-{len(steps):02}", task_id=task_id, task_version=task["version"],
                           mode=mode, response=answers(task) if response is None else response,
                           playback={**playback, **changed_playback}, markers=[{"ms": 1200}])
            expected = desktop.submit_attempt(request)
            expected.pop("created_at")
            steps.append({"request": request, "attempt": expected, "stats": desktop.stats()})

        blind = plans["l0_actions"]["stages"]["stage_2_blind"]["task_ids"][0]
        holdout = plans["l0_actions"]["stages"]["stage_4_holdout"]["task_ids"][0]
        attempt(blind, "first_practice", {})
        attempt(blind, "same_clip_recovery")
        attempt(holdout, "next_day_transfer", captions_exposed=True, hints_exposed=True, hints_exposed_count=2,
                speeds_used=[1, 0.8], completed_full_first_play=False)
        attempt(holdout, "next_day_transfer")
        used_types = {"action_choice"}
        for task in self.seed["tasks"]:
            if task["response_type"] not in used_types:
                attempt(task["id"], "first_practice")
                used_types.add(task["response_type"])
        self.assertEqual(len(used_types), 5)

        subtitle_requests = [
            dict(filename="sample.srt", text="\ufeff1\r\n00:00:01,100 --> 00:00:03,000\r\nBob: One &ndash; more.\r\n\r\n"
                 "2\r\n00:00:02,100 --> 00:00:04,000\r\nAna: Yes.\r\n", global_offset_ms=-200,
                 edits=[dict(turn_id="turn-2", end_ms=3500, speaker={"name": "Ana Ruiz", "id": "ana"})]),
            dict(filename="sample.vtt", text="\ufeffWEBVTT\n\nNOTE ignored\n\n"
                 "cue-1\n00:01.000 --> 00:02.800 align:start\n<v Alice &amp; co>Hi <b>there</b><v Bob>Hey\n\n"
                 "00:02.500 --> 00:03.750\nAna: overlap &NotEqualTilde;.\n", global_offset_ms=250,
                 edits={"turn-2": {"start_ms": 1400, "text_status": "draft"}}),
        ]
        oracle = {"packs": packs, "plans": plans, "steps": steps, "subtitles": [
            [payload, desktop.import_parse_subtitles(payload)] for payload in subtitle_requests
        ]}
        result = subprocess.run(
            ["node", "-e", NODE_ROUNDTRIP, str(ENGINE), str(self.seed_path)],
            input=json.dumps(oracle, ensure_ascii=False), cwd=PROJECT_ROOT,
            capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")


NODE_ROUNDTRIP = r"""
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const engine = require(process.argv[1]);
const seed = JSON.parse(readFileSync(process.argv[2], "utf8"));
const expected = JSON.parse(readFileSync(0, "utf8"));

(async () => {
  assert.equal(globalThis.EarCraftOffline, engine);
  const { ready, request, mediaURL } = engine;
  await Promise.all([ready(seed), ready()]);
  assert.deepEqual(await request("health"), { status: "ok", mode: "offline" });
  assert.equal((await request("network-info")).offline_app, true);
  assert.equal((await request("tools/probe")).whisper_cpp.available, false);
  assert.deepEqual(await request("packs"), expected.packs);
  for (const [pack, plan] of Object.entries(expected.plans)) {
    const actual = await request("session-plan?pack_id=" + pack);
    assert.equal(Object.keys(actual.stages).length, 4);
    assert.deepEqual(actual, plan);
  }
  assert.equal((await request("clips?pack_id=l0_actions")).length, 2);
  assert.deepEqual(await request("attempts"), []);
  assert.equal((await request("stats")).summary.total_attempts, 0);
  assert.equal(mediaURL("demo/a b.wav"), "./media/demo/a%20b.wav");
  for (const [index, step] of expected.steps.entries()) {
    const { created_at, ...actual } = await request("attempts", step.request);
    assert.ok(created_at);
    assert.deepEqual(actual, step.attempt);
    const stats = await request("stats");
    assert.deepEqual(stats, step.stats);
    if (index === 1) {
      assert.equal(stats.summary.overall_same_clip_recovery.display, "1/1");
      assert.equal(stats.summary.overall_strict_transfer.display, "0/0");
      assert.equal(stats.pending_transfers[0].has_recovery, true);
    }
    if (index === 3) {
      assert.equal(stats.summary.overall_strict_transfer.display, "1/1");
      assert.equal(stats.pending_transfers.length, 0);
    }
  }
  for (const [payload, parsed] of expected.subtitles) {
    assert.deepEqual(await request("import/parse-subtitles", payload), parsed);
  }
  assert.deepEqual(await request("import/draft-transcript", {}), { available: false,
    reason: "离线 App 模式暂未内置 whisper.cpp，请直接导入 SRT/VTT 字幕或手动新增话轮。", turns: [] });
  const form = new FormData();
  form.append("media", new Blob([new Uint8Array([1, 2, 3, 4])], { type: "audio/wav" }), "test.wav");
  form.append("payload", JSON.stringify({ clip: { id: "my-clip", pack_id: "local_imports", title: "本地材料" },
    subtitles: { filename: "test.srt", text: "1\n00:00:00,100 --> 00:00:00,750\nRay: Listen again." },
    auto_create_task: true }));
  const clip = await request("import/commit", form);
  assert.match(clip.asset_ref, /^idb:\/\//);
  const url = mediaURL(clip.asset_ref);
  assert.match(url, /^blob:/);
  assert.deepEqual([...new Uint8Array(await (await fetch(url)).arrayBuffer())], [1, 2, 3, 4]);
  assert.equal(clip.task.items[0].answer, "again");
  assert.equal(clip.points[0].examples[0].clip_id, clip.id);
  const importedAttempt = await request("attempts", { task_id: clip.task.id, response: "ＡＧＡＩＮ！" });
  assert.equal(importedAttempt.passed, true);
  assert.equal((await request("attempts?task_id=" + clip.task.id)).length, 1);
  assert.equal(await request("clips/my-clip?cascade=true", undefined, "DELETE"), null);
  assert.deepEqual(await request("tasks?clip_id=my-clip"), []);
  assert.deepEqual(await request("attempts?task_id=" + clip.task.id), []);
  assert.equal(mediaURL(clip.asset_ref), "");
  await assert.rejects(fetch(url));
  await assert.rejects(request("clips/l0_primary?cascade=true", undefined, "DELETE"), /内置演示素材不可删除/);
  await assert.rejects(request("import/commit", { clip: { id: "broken" }, auto_create_task: true }),
    /自动出题需要/);
  await assert.rejects(request("clips/broken"), /找不到记录/);
  const metadata = await request("import/commit", { clip: { id: "metadata", asset_ref: "demo/l0_primary.wav" } });
  assert.equal(metadata.asset_ref, "demo/l0_primary.wav");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
"""
