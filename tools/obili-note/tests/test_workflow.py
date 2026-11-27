#!/usr/bin/env python3
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from bilibili_intake import inspect_many, inspect_source, normalize_source
from intake_common import enrich_candidate, read_json, write_json
from note_preferences import (
    apply_core,
    load_preferences,
    preference_diff,
    propose_core,
    record_preference,
    rollback_core,
    rollback_preferences,
)
from note_writer import apply_write_plan, build_write_plan, rollback_apply
from screenshot_intake import apply_screening, make_batch, merge_observations, report_batch, run_ocr
from vault_map import recommend_many, recommend_positions, scan_vault

BV1 = "BV1dPnM6NE7G"
BV2 = "BV1MYxm6jENg"
BV3 = "BV18hWx6nEnc"
BV4 = "BV1ghbL6uEfr"


def video_view(bvid=BV1, title="AE 教程", page_count=1, season=None):
    pages = [{"page": index, "cid": 1000 + index, "part": f"第 {index} 部分", "duration": 60} for index in range(1, page_count + 1)]
    view = {
        "bvid": bvid,
        "aid": 123456,
        "title": title,
        "desc": "public description",
        "pic": "https://example.test/cover.jpg",
        "pubdate": 1794200000,
        "owner": {"name": "测试 UP"},
        "pages": pages,
    }
    if season:
        view["ugc_season"] = {
            "id": 99,
            "title": season,
            "sections": [{
                "id": 1,
                "title": "第一季",
                "episodes": [
                    {"bvid": BV1, "aid": 123456, "title": "成员一"},
                    {"bvid": BV2, "aid": 223456, "title": "成员二"},
                    {"bvid": BV1, "aid": 123456, "title": "重复成员一"},
                ],
            }],
        }
    return view


def candidate(bvid=BV1, title="AE 空组模糊教程", primary="教程贴", software="After Effects"):
    return enrich_candidate({
        "bvid": bvid,
        "aid": 123456,
        "title": title,
        "owner": "测试 UP",
        "cover": "https://example.test/cover.jpg",
        "screening_status": "keep",
        "classification": {"primary_type": primary, "other_types": []},
        "screening_reason": "标题说明操作主题，封面显示对应软件面板",
        "software": software,
    })


def assessment(item, decision="keep", primary="教程贴", title_reason="标题有明确教学主题", cover_reason="封面为软件操作界面"):
    return {
        "candidate_id": item["candidate_id"],
        "decision": decision,
        "primary_type": primary,
        "other_types": [],
        "title_reason": title_reason,
        "cover_reason": cover_reason,
        "reason": "标题与封面共同支持该判断",
    }


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.vault = self.root / "Vault"
        self.vault.mkdir()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def note(self, relative, text="正文\n"):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def prepare_vault(self):
        self.note("AE教程/既有教程.md", f"> [来源](https://www.bilibili.com/video/{BV1}/)\n")
        self.note("Blender三维/几何节点.md", "## 总纲\n")
        self.note("设计理论 经验 规律/MOC.md", "[[既有教程]]\n")
        self.note("软件资源/工具收集.md", "## 资源\n")
        self.note("软件教程/After Effects/入门.md", "---\nstatus: 待看\ntags: [教程]\n---\n")
        self.note("PV MAD MG笔记/AE 动效教程.md", "## 总纲\n")
        self.note("AE插件、脚本编写/表达式资源.md", "## 资源\n")
        self.note("秘密/private.md", "不读取\n")
        self.note(".obsidian/hidden.md", "不读取\n")
        self.note("图片存储/attachment.md", "不读取\n")
        return scan_vault(self.vault, ["秘密"])


class LinkAndScreeningTests(TempCase):
    def test_normalize_bv_av_short_and_favorites(self):
        self.assertEqual(normalize_source(BV1)["bvid"], BV1)
        self.assertEqual(normalize_source("av123456")["aid"], 123456)
        resolved = f"https://www.bilibili.com/video/{BV1}/?p=2&spm_id_from=test"
        result = normalize_source("https://b23.tv/abc", lambda url: resolved)
        self.assertEqual((result["bvid"], result["page"]), (BV1, 2))
        favorites = normalize_source("https://www.bilibili.com/favlist?fid=123")
        self.assertEqual(favorites["status"], "needs_authorized_page")
        self.assertEqual(normalize_source("https://example.test/video")["kind"], "unknown")

    def test_duplicate_links_are_merged_before_screening(self):
        result = inspect_many([BV1, BV1], "current", "auto", [], False, fetcher=lambda descriptor: video_view(BV1))
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["duplicate_count"], 2)
        self.assertEqual(result["duplicate_candidates"][0]["count"], 2)

    def test_single_multi_p_and_season_are_metadata_driven(self):
        views = {BV1: video_view(BV1), BV2: video_view(BV2, page_count=3), BV3: video_view(BV3, season="系列")}
        records = [
            inspect_source(bvid, fetcher=lambda descriptor: views[descriptor["bvid"]])
            for bvid in (BV1, BV2, BV3)
        ]
        self.assertEqual([record["kind"] for record in records], ["single", "multi_p", "ugc_season"])
        self.assertTrue(all(not record["expanded"] for record in records))
        self.assertEqual(records[2]["season"]["recognizable_entry_count"], 3)
        self.assertEqual(records[2]["season"]["unique_bvid_count"], 2)
        self.assertEqual(len(records[2]["season"]["duplicate_bvids"]), 1)

    def test_expansion_requires_confirmation(self):
        with self.assertRaises(PermissionError):
            inspect_source(BV1, scope="all", fetcher=lambda descriptor: video_view(BV1, season="系列"))

    def test_current_all_selected_and_member_skip(self):
        views = {BV1: video_view(BV1, season="系列"), BV2: video_view(BV2, title="第二成员")}
        current = inspect_source(BV1, fetcher=lambda descriptor: views[descriptor["bvid"]])
        self.assertEqual(len(current["candidates"]), 1)
        self.assertEqual(current["candidates"][0]["collection"]["title"], "系列")
        expanded = inspect_source(BV1, scope="all", confirmed=True, fetcher=lambda descriptor: views[descriptor["bvid"]])
        self.assertEqual(len(expanded["candidates"]), 2)
        self.assertEqual(len(expanded["duplicates"]), 1)
        selected = inspect_source(BV1, scope="selected", items=["2"], confirmed=True, fetcher=lambda descriptor: views[descriptor["bvid"]])
        self.assertEqual(selected["candidates"][0]["bvid"], BV2)
        screened = apply_screening(expanded, [
            assessment(expanded["candidates"][0]),
            assessment(expanded["candidates"][1], decision="skip", primary=None),
        ])
        self.assertEqual(len(screened["keep"]), 1)
        self.assertEqual(len(screened["skip"]), 1)
        pages = inspect_source(BV2, scope="all", expand="pages", confirmed=True, fetcher=lambda descriptor: video_view(BV2, page_count=3))
        self.assertEqual(len(pages["candidates"]), 3)
        self.assertTrue(pages["candidates"][1]["separate_page"])

    def test_five_allowed_types_are_kept(self):
        intake = {"candidates": [candidate(f"BV00000000{index:02d}", f"教程 {index}") for index in range(5)]}
        types = ["教程贴", "思路贴", "介绍贴", "信息贴", "软件资源贴"]
        result = apply_screening(intake, [assessment(item, primary=kind) for item, kind in zip(intake["candidates"], types)])
        self.assertEqual(len(result["keep"]), 5)
        self.assertEqual([item["classification"]["primary_type"] for item in result["candidates"]], types)

    def test_skip_pending_and_no_keyword_shortcut(self):
        items = [candidate(BV1), candidate(BV2, "普通 vlog"), candidate(BV3, "教程标题但信息不足")]
        result = apply_screening({"candidates": items}, [
            assessment(items[0], decision="pending", title_reason="标题不够明确", cover_reason="封面不含操作信息"),
            assessment(items[1], decision="skip", primary=None, title_reason="日常记录", cover_reason="生活画面"),
            assessment(items[2], decision="keep", cover_reason=""),
        ])
        self.assertEqual(len(result["skip"]), 1)
        self.assertEqual(len(result["pending"]), 2)
        self.assertNotIn(items[2]["candidate_id"], result["keep"])

    def test_access_failure_is_not_empty_collection(self):
        def denied(descriptor):
            raise RuntimeError("login or private permission required")
        result = inspect_many([BV1], "current", "auto", [], False, fetcher=denied)
        self.assertEqual(len(result["pending"]), 1)
        self.assertIn("permission", result["records"][0]["errors"][0]["message"])
        self.assertNotIn("season", result["records"][0])


class ScreenshotTests(TempCase):
    def test_detail_and_multipage_favorites_merge(self):
        observations = [
            {"image": "p1.png", "page_type": "favorites", "favorites_name": "教程", "page_number": 1, "items": [
                {"title": "AE 空组模糊", "owner": "UP", "id_text": BV1, "order": 1},
                {"title": "无链接条目", "owner": "UP2", "order": 2},
            ]},
            {"image": "p2.png", "page_type": "favorites", "favorites_name": "教程", "page_number": 2, "items": [
                {"title": "重复标题", "owner": "UP3", "id_text": BV1, "order": 1},
                {"title": "Blender 节点", "owner": "UP4", "order": 2},
            ]},
        ]
        result = merge_observations(observations, self.scratch)
        self.assertEqual(len(result["candidates"]), 3)
        self.assertEqual(len(result["duplicates"]), 1)
        self.assertTrue(result["continuous_pages"])
        unresolved = [item for item in result["candidates"] if item["needs_link"]]
        self.assertEqual(len(unresolved), 2)
        self.assertTrue(all(item["status"] == "待补充链接／待确认" for item in unresolved))

    def test_batch_n_pages_and_report_stop(self):
        observations = [
            {"image": f"p{page}.png", "page_type": "favorites", "favorites_name": "教程", "page_number": page, "items": [{"title": f"视频 {page}", "owner": "UP"}]}
            for page in (1, 2, 3)
        ]
        with self.assertRaises(ValueError):
            make_batch(observations, "教程", 1, 0, self.scratch)
        first = make_batch(observations, "教程", 1, 2, self.scratch)
        self.assertEqual(first["page_numbers"], [1, 2])
        self.assertTrue(first["next_requires_confirmation"])
        reported = report_batch(first)
        self.assertEqual(reported["status"], "awaiting_next_confirmation")
        write_json(self.scratch / "first.json", first)
        second = make_batch(observations, "教程", 3, 1, self.scratch, [self.scratch / "first.json"])
        self.assertEqual(second["page_numbers"], [3])

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("swift"), "macOS Swift/Vision required")
    def test_real_macos_vision_ocr(self):
        from PIL import Image, ImageDraw, ImageFont
        font_path = Path("/System/Library/Fonts/Hiragino Sans GB.ttc")
        if not font_path.is_file():
            self.skipTest("OCR fixture font is unavailable")
        image_path = self.scratch / "favorites.png"
        image = Image.new("RGB", (1400, 700), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(str(font_path), 44)
        draw.text((60, 60), "收藏夹：动效教程", font=font, fill="black")
        draw.text((60, 180), "AE 空组对图层模糊技巧", font=font, fill="black")
        draw.text((60, 300), BV1, font=font, fill="black")
        image.save(image_path)
        result = run_ocr([image_path], self.scratch / "ocr")[0]
        self.assertEqual(result["status"], "ocr_completed", result.get("reason"))
        self.assertIn("AE 空组对图层模糊技巧", result["text"])
        self.assertIn("BV", result["text"])
        self.assertTrue(result["lines"])


class VaultAndWritingTests(TempCase):
    def test_scan_exclusions_frontmatter_indexes_and_ids(self):
        self.note("Nuke/Mocha 摄像机反求.md", "## 总纲\n")
        self.note("Page 笔记主页/Page.md", "[[既有教程]]\n")
        result = self.prepare_vault()
        paths = {note["path"] for note in result["notes"]}
        self.assertNotIn("秘密/private.md", paths)
        self.assertNotIn(".obsidian/hidden.md", paths)
        self.assertNotIn("图片存储/attachment.md", paths)
        self.assertIn(BV1, result["existing_ids"]["bvids"])
        self.assertIn("设计理论 经验 规律/MOC.md", result["indexes"])
        self.assertIn("Page 笔记主页/Page.md", result["indexes"])
        self.assertNotIn("Nuke/Mocha 摄像机反求.md", result["indexes"])
        self.assertEqual(result["status_values"], {"待看": 1})
        self.assertTrue(result["directory_mappings"])

    def test_three_to_four_unique_recommendations(self):
        vault_map = self.prepare_vault()
        result = recommend_positions(candidate(), vault_map)
        self.assertGreaterEqual(len(result["options"]), 3)
        self.assertLessEqual(len(result["options"]), 4)
        self.assertEqual(len({item["path"] for item in result["options"]}), len(result["options"]))
        self.assertTrue(result["options"][0]["recommended"])
        self.assertTrue(all(item["reason"] for item in result["options"]))
        unscreened = {"candidates": [dict(candidate(), screening_status="unreviewed")]}
        self.assertEqual(recommend_many(unscreened, vault_map)["placements"], [])

    def test_new_software_directory_and_alias(self):
        vault_map = self.prepare_vault()
        rive = candidate(BV4, "Rive 交互动画教程", software="Rive")
        result = recommend_positions(rive, vault_map, {"new_software_parents": {"Rive": "软件教程"}})
        new_options = [item for item in result["options"] if item["requires_new_folder"]]
        self.assertEqual(new_options[0]["path"], "软件教程/Rive")
        self.note("Rive笔记/既有.md", "## 总纲\n")
        aliased_map = scan_vault(self.vault, ["秘密"])
        aliased = recommend_positions(rive, aliased_map, {"new_software_parents": {"Rive": "软件教程"}})
        self.assertFalse(any(item["requires_new_folder"] for item in aliased["options"]))

    def test_duplicate_requires_decision_and_no_write(self):
        vault_map = self.prepare_vault()
        item = candidate()
        plan = build_write_plan({"candidates": [item]}, {"placements": []}, vault_map, {item["candidate_id"]: {"path": "AE教程"}}, self.scratch)
        self.assertEqual(plan["status"], "needs_user_input")
        with self.assertRaises(ValueError):
            apply_write_plan(plan, plan["plan_hash"], True)

    def test_create_confirm_metadata_note_and_rollback(self):
        vault_map = self.prepare_vault()
        item = candidate(BV4, "全新的 AE 教程")
        plan = build_write_plan({"candidates": [item]}, {"placements": []}, vault_map, {item["candidate_id"]: {"path": "AE教程"}}, self.scratch)
        target = self.vault / "AE教程/全新的 AE 教程.md"
        self.assertFalse(target.exists())
        with self.assertRaises(PermissionError):
            apply_write_plan(plan, plan["plan_hash"], False)
        log = apply_write_plan(plan, plan["plan_hash"], True)
        text = target.read_text()
        self.assertIn(BV4, text)
        self.assertIn("来源批次", text)
        self.assertIn("尚未生成视频正文笔记", text)
        self.assertNotIn("观看结论", text)
        rollback_apply(self.scratch / "apply-log.json", plan["plan_hash"], True)
        self.assertFalse(target.exists())
        self.assertEqual(read_json(self.scratch / "apply-log.json")["status"], "rolled_back")

    def test_local_cover_copy_and_rollback(self):
        from PIL import Image
        vault_map = self.prepare_vault()
        cover = self.scratch / "cover.png"
        Image.new("RGB", (20, 20), "blue").save(cover)
        item = candidate(BV4, "封面归档")
        item["cover"] = str(cover)
        plan = build_write_plan({"candidates": [item]}, {"placements": []}, vault_map, {item["candidate_id"]: {"path": "AE教程"}}, self.scratch)
        apply_write_plan(plan, plan["plan_hash"], True)
        copied = self.vault / "图片存储/封面归档-cover.png"
        self.assertTrue(copied.exists())
        self.assertIn("![[图片存储/封面归档-cover.png]]", (self.vault / "AE教程/封面归档.md").read_text())
        rollback_apply(self.scratch / "apply-log.json", plan["plan_hash"], True)
        self.assertFalse(copied.exists())

    def test_update_existing_metadata_and_restore(self):
        vault_map = self.prepare_vault()
        item = candidate()
        original = self.vault / "AE教程/既有教程.md"
        before = original.read_bytes()
        plan = build_write_plan({"candidates": [item]}, {"placements": []}, vault_map, {item["candidate_id"]: {"path": "AE教程", "duplicate_action": "add_collection"}}, self.scratch)
        apply_write_plan(plan, plan["plan_hash"], True)
        self.assertIn("视频归档补充", original.read_text())
        rollback_apply(self.scratch / "apply-log.json", plan["plan_hash"], True)
        self.assertEqual(original.read_bytes(), before)

    def test_move_existing_note_and_restore(self):
        vault_map = self.prepare_vault()
        item = candidate()
        source = self.vault / "AE教程/既有教程.md"
        target = self.vault / "PV MAD MG笔记/AE 空组模糊教程.md"
        plan = build_write_plan({"candidates": [item]}, {"placements": []}, vault_map, {item["candidate_id"]: {"path": "PV MAD MG笔记", "confirm_new_folder": True, "duplicate_action": "move"}}, self.scratch)
        apply_write_plan(plan, plan["plan_hash"], True)
        self.assertFalse(source.exists())
        self.assertTrue(target.exists())
        rollback_apply(self.scratch / "apply-log.json", plan["plan_hash"], True)
        self.assertTrue(source.exists())
        self.assertFalse(target.exists())

    def test_batch_duplicate_id_needs_decision(self):
        vault_map = self.prepare_vault()
        first = candidate(BV4, "不同标题一")
        second = candidate(BV4, "不同标题二")
        second["candidate_id"] += ":second"
        selections = {
            first["candidate_id"]: {"path": "Blender三维"},
            second["candidate_id"]: {"path": "AE教程"},
        }
        plan = build_write_plan({"candidates": [first, second]}, {"placements": []}, vault_map, selections, self.scratch)
        self.assertEqual(plan["status"], "needs_user_input")
        with self.assertRaises(ValueError):
            apply_write_plan(plan, plan["plan_hash"], True)
        self.assertFalse((self.vault / "Blender三维/不同标题一.md").exists())
        self.assertFalse((self.vault / "AE教程/不同标题二.md").exists())

    def test_update_without_duplicate_is_rejected(self):
        vault_map = self.prepare_vault()
        item = candidate(BV4, "没有重复")
        plan = build_write_plan({"candidates": [item]}, {"placements": []}, vault_map, {item["candidate_id"]: {"path": "AE教程", "duplicate_action": "update_metadata"}}, self.scratch)
        self.assertEqual(plan["status"], "needs_user_input")

    def test_skipped_candidate_cannot_write(self):
        vault_map = self.prepare_vault()
        item = candidate(BV4)
        item["screening_status"] = "skip"
        plan = build_write_plan({"candidates": [item]}, {"placements": []}, vault_map, {item["candidate_id"]: {"path": "AE教程"}}, self.scratch)
        self.assertEqual(plan["status"], "needs_user_input")


class PreferenceTests(TempCase):
    def test_once_future_diff_and_rollback(self):
        store = self.scratch / "preferences"
        once = record_preference(store, {"kind": "alias", "software": "Rive", "alias": "rv", "apply_to_future": False}, True)
        self.assertEqual(once["status"], "recorded_once")
        self.assertEqual(load_preferences(store)["revision"], 0)
        record_preference(store, {"kind": "batch_pages", "pages": 2, "apply_to_future": True}, True)
        record_preference(store, {"kind": "alias", "software": "Rive", "alias": "rv", "apply_to_future": True}, True)
        record_preference(store, {"kind": "directory_mapping", "software": "Rive", "path": "Rive笔记", "apply_to_future": True}, True)
        current = load_preferences(store)
        self.assertEqual(current["batch_pages"], 2)
        self.assertEqual(current["aliases"]["Rive"], ["rv"])
        self.assertIn("Rive笔记", preference_diff(store, 0, 0))
        restored = rollback_preferences(store, 0, True)
        self.assertIsNone(restored["batch_pages"])
        self.assertEqual(restored["aliases"], {})
        core = record_preference(store, {"kind": "note_template", "apply_to_future": True}, True)
        self.assertEqual(core["status"], "core_review_required")

    def test_core_proposal_apply_rollback_and_base_mismatch(self):
        store = self.scratch / "preferences"
        skill = self.scratch / "skill"
        skill.mkdir()
        original = skill / "SKILL.md"
        original.write_text("old core\n")
        updated = self.scratch / "updated.md"
        updated.write_text("new core\n")
        proposal = propose_core(store, skill, [("SKILL.md", updated)], "测试核心规则差异")
        with self.assertRaises(PermissionError):
            apply_core(store, proposal["proposal_id"], skill, False)
        apply_core(store, proposal["proposal_id"], skill, True)
        self.assertEqual(original.read_text(), "new core\n")
        rollback_core(store, proposal["proposal_id"], skill, True)
        self.assertEqual(original.read_text(), "old core\n")
        second = propose_core(store, skill, [("SKILL.md", updated)], "再次应用")
        original.write_text("another user edit\n")
        with self.assertRaises(ValueError):
            apply_core(store, second["proposal_id"], skill, True)
        self.assertEqual(original.read_text(), "another user edit\n")


if __name__ == "__main__":
    unittest.main()
