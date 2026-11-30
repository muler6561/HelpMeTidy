"""
backend/test_storage.py - SQLiteBackend 與 help_me_tidy.tools 整合測試
驗證 ToolBackend 契約、圖片驗證、去重優先於版本檢查、完成進度保留與跨重啟持久化。
"""

import tempfile
import unittest
from pathlib import Path

from help_me_tidy.scene import Question, SceneAnalysis
from help_me_tidy.tools import ToolContext, Tools, UserActions

from backend.schemas import MessageRole
from backend.storage import MAX_IMAGE_SIZE_BYTES, SQLiteBackend

FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def make_scene(image_id: str, confirmed: bool = False) -> SceneAnalysis:
    return SceneAnalysis.model_validate(
        {
            "image_ids": [image_id],
            "items": [
                {
                    "item_id": "item_book",
                    "name": "課本",
                    "observed_region_id": "reg_desk",
                    "observation": "桌上的課本",
                    "needs_confirmation": False,
                },
                {
                    "item_id": "item_pen",
                    "name": "文具盒",
                    "observed_region_id": "reg_desk",
                    "observation": "桌上的文具盒",
                    "needs_confirmation": False,
                },
            ],
            "regions": [
                {
                    "region_id": "reg_desk",
                    "name": "桌面",
                    "availability": "available",
                    "dimensions": {"width_cm": None, "depth_cm": None, "height_cm": None},
                    "needs_confirmation": False,
                },
                {
                    "region_id": "reg_drawer",
                    "name": "第一層抽屜",
                    "availability": "available",
                    "dimensions": {"width_cm": None, "depth_cm": None, "height_cm": None},
                    "needs_confirmation": False,
                },
                {
                    "region_id": "reg_shelf",
                    "name": "書架中層",
                    "availability": "unknown",
                    "dimensions": {"width_cm": None, "depth_cm": None, "height_cm": None},
                    "needs_confirmation": True,
                },
            ],
            "relations": [
                {"item_id": "item_book", "region_id": "reg_desk", "relation": "on"},
                {"item_id": "item_pen", "region_id": "reg_desk", "relation": "on"},
            ],
            "questions": [
                {
                    "question_id": "q_shelf",
                    "text": "書架中層可以使用嗎？",
                    "related_ids": ["reg_shelf"],
                }
            ],
            "confirmed": confirmed,
        }
    )


def make_plan_v1(based_on_revision: int) -> dict:
    return {
        "plan_id": "plan_01",
        "plan_version": 1,
        "based_on_revision": based_on_revision,
        "change_reason": "初次規劃",
        "assignments": [
            {
                "item_id": "item_book",
                "region_id": "reg_drawer",
                "reason": "收進抽屜",
                "fit_status": "unknown",
            },
            {
                "item_id": "item_pen",
                "region_id": "reg_desk",
                "reason": "常用放桌面",
                "fit_status": "unknown",
            },
        ],
        "steps": [
            {
                "step_id": "step_book_v1",
                "instruction": "確認抽屜空間後放入課本",
                "item_ids": ["item_book"],
                "target_region_id": "reg_drawer",
                "status": "pending",
                "completed_at": None,
            },
            {
                "step_id": "step_pen_v1",
                "instruction": "將文具盒整理到桌面右側",
                "item_ids": ["item_pen"],
                "target_region_id": "reg_desk",
                "status": "pending",
                "completed_at": None,
            },
        ],
        "pending_confirmations": ["尚未確認抽屜容量"],
    }


class TestSQLiteBackend(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test.db"
        self.images_dir = Path(self.tmp_dir.name) / "images"
        self.backend = SQLiteBackend(db_path=self.db_path, images_dir=self.images_dir)
        self.tools = Tools(self.backend)
        self.actions = UserActions(self.backend)

    def tearDown(self) -> None:
        self.backend.close()
        self.tmp_dir.cleanup()

    def _bootstrap_confirmed_session(self) -> tuple[str, int, str]:
        sid = self.backend.create_session(request_id="init_ses")["data"]["session_id"]
        img_res = self.backend.store_images(
            ToolContext(session_id=sid, operation_id="init_img", expected_revision=0),
            [{"content": FAKE_JPEG}],
        )
        self.assertTrue(img_res["ok"], img_res)
        img_id = img_res["data"][0]["image_id"]

        scene = make_scene(img_id, confirmed=False)
        save_res = self.backend.save_scene(
            ToolContext(session_id=sid, operation_id="init_save", expected_revision=1),
            scene,
        )
        self.assertTrue(save_res["ok"], save_res)

        conf_res = self.backend.confirm_scene(
            ToolContext(session_id=sid, operation_id="init_conf", expected_revision=2),
            scene,
        )
        self.assertTrue(conf_res["ok"], conf_res)
        return sid, conf_res["revision"], img_id

    def test_create_session_idempotency(self) -> None:
        r1 = self.backend.create_session(request_id="req_ses_1")
        r2 = self.backend.create_session(request_id="req_ses_1")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["revision"], 0)
        self.assertEqual(r1["data"]["session_id"], r2["data"]["session_id"])

        # 不同內容使用同 request_id 被拒絕
        scene = make_scene("img_x", confirmed=True)
        r3 = self.backend.create_session(scene=scene, request_id="req_ses_1")
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["error"]["code"], "IDEMPOTENCY_CONFLICT")

    def test_store_images_validation_and_rollback_cleanup(self) -> None:
        sid = self.backend.create_session()["data"]["session_id"]

        # 合法 JPEG + PNG
        res = self.backend.store_images(
            ToolContext(session_id=sid, operation_id="op_img_ok", expected_revision=0),
            [{"content": FAKE_JPEG}, {"content": FAKE_PNG}],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["revision"], 1)
        self.assertEqual(len(res["data"]), 2)
        img_id = res["data"][0]["image_id"]
        self.assertEqual(self.backend.get_image_bytes(sid, img_id), FAKE_JPEG)

        # 偽造圖片內容（第一張合法、第二張不合法）-> 交易回滾且不得留下孤立檔案
        before_files = list((self.images_dir / sid).glob("*"))
        bad_res = self.backend.store_images(
            ToolContext(session_id=sid, operation_id="op_img_bad", expected_revision=1),
            [{"content": FAKE_JPEG}, {"content": b"not a real image"}],
        )
        self.assertFalse(bad_res["ok"])
        self.assertEqual(bad_res["error"]["code"], "UNSUPPORTED_IMAGE_TYPE")
        self.assertEqual(len(list((self.images_dir / sid).glob("*"))), len(before_files))

        # 超過 5 張
        too_many = self.backend.store_images(
            ToolContext(session_id=sid, operation_id="op_img_many", expected_revision=1),
            [{"content": FAKE_JPEG} for _ in range(6)],
        )
        self.assertFalse(too_many["ok"])
        self.assertEqual(too_many["error"]["code"], "INVALID_REQUEST")

        # 超過 10 MiB
        too_big = self.backend.store_images(
            ToolContext(session_id=sid, operation_id="op_img_big", expected_revision=1),
            [{"content": b"\xff\xd8\xff" + b"\x00" * MAX_IMAGE_SIZE_BYTES}],
        )
        self.assertFalse(too_big["ok"])
        self.assertEqual(too_big["error"]["code"], "IMAGE_TOO_LARGE")

    def test_scene_rename_keeps_id_and_rejects_entity_mutation(self) -> None:
        sid = self.backend.create_session()["data"]["session_id"]
        img_id = self.backend.store_images(
            ToolContext(session_id=sid, operation_id="img1", expected_revision=0),
            [{"content": FAKE_JPEG}],
        )["data"][0]["image_id"]

        # save_scene 強制將 confirmed 設為 False
        raw_scene = make_scene(img_id, confirmed=True)
        saved = self.backend.save_scene(
            ToolContext(session_id=sid, operation_id="save1", expected_revision=1),
            raw_scene,
        )
        self.assertTrue(saved["ok"])
        self.assertFalse(saved["data"]["confirmed"])

        # 嘗試更換 item_id -> 拒絕
        mutated = raw_scene.model_copy(deep=True)
        mutated.items[0].item_id = "item_hacked"
        mutated.relations[0].item_id = "item_hacked"
        bad_conf = self.backend.confirm_scene(
            ToolContext(session_id=sid, operation_id="conf_bad", expected_revision=2),
            mutated,
        )
        self.assertFalse(bad_conf["ok"])
        self.assertEqual(bad_conf["error"]["code"], "INVALID_SCENE")

        # 僅改名稱並保留原 item_id -> 成功且 confirmed=True
        renamed = raw_scene.model_copy(deep=True)
        renamed.items[0].name = "線性代數課本"
        ok_conf = self.backend.confirm_scene(
            ToolContext(session_id=sid, operation_id="conf_ok", expected_revision=2),
            renamed,
        )
        self.assertTrue(ok_conf["ok"])
        self.assertTrue(ok_conf["data"]["confirmed"])
        self.assertEqual(ok_conf["data"]["items"][0]["item_id"], "item_book")
        self.assertEqual(ok_conf["data"]["items"][0]["name"], "線性代數課本")

    def test_tools_plan_validation_idempotency_and_replanning(self) -> None:
        sid, rev, _ = self._bootstrap_confirmed_session()
        read_ctx = ToolContext(session_id=sid)

        # 未知工具不讀 session，revision 為 None
        unknown = self.tools.call("nonexistent_tool", {}, read_ctx)
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"]["code"], "UNKNOWN_TOOL")
        self.assertIsNone(unknown["revision"])

        # validate_plan：fit_status=confirmed 在無容量證據時必須不通過
        bad_plan = make_plan_v1(based_on_revision=rev)
        bad_plan["assignments"][0]["fit_status"] = "confirmed"
        val_bad = self.tools.validate_plan(read_ctx, bad_plan)
        self.assertTrue(val_bad["ok"])
        self.assertFalse(val_bad["data"]["valid"])

        # save_plan 失敗不得留下成功去重紀錄，且版本不變
        save_bad = self.tools.save_plan(
            ToolContext(session_id=sid, operation_id="op_save_v1", expected_revision=rev),
            bad_plan,
        )
        self.assertFalse(save_bad["ok"])
        self.assertEqual(save_bad["error"]["code"], "PLAN_INVALID")
        self.assertEqual(save_bad["revision"], rev)

        # 以同一 operation_id 送出合法計畫 -> 成功
        good_v1 = make_plan_v1(based_on_revision=rev)
        save_ok = self.tools.save_plan(
            ToolContext(session_id=sid, operation_id="op_save_v1", expected_revision=rev),
            good_v1,
        )
        self.assertTrue(save_ok["ok"], save_ok)
        self.assertEqual(save_ok["revision"], rev + 1)

        # 重播相同 operation_id（即使目前 revision 已前進）-> 原樣回傳不報版本衝突
        replay = self.tools.save_plan(
            ToolContext(session_id=sid, operation_id="op_save_v1", expected_revision=rev),
            good_v1,
        )
        self.assertTrue(replay["ok"])
        self.assertEqual(replay["revision"], rev + 1)

        # 同 operation_id 換不同內容 -> IDEMPOTENCY_CONFLICT
        tampered = make_plan_v1(based_on_revision=rev)
        tampered["change_reason"] = "竄改理由"
        conflict = self.tools.save_plan(
            ToolContext(session_id=sid, operation_id="op_save_v1", expected_revision=rev),
            tampered,
        )
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # save_plan 不新增已確認位置，僅有建議位置
        loc_before = self.tools.lookup_item_location(read_ctx, "item_book")
        self.assertTrue(loc_before["ok"])
        self.assertIsNone(loc_before["data"]["location"])
        self.assertEqual(loc_before["data"]["suggested_region_id"], "reg_drawer")

        # 使用者完成無關步驟（文具盒）
        rev = save_ok["revision"]
        comp = self.actions.complete_step(
            ToolContext(session_id=sid, operation_id="op_comp_pen", expected_revision=rev),
            plan_version=1,
            step_id="step_pen_v1",
        )
        self.assertTrue(comp["ok"], comp)
        completed_at = comp["data"]["step"]["completed_at"]
        rev = comp["revision"]

        # 以新 operation_id 重複完成同一步驟 -> 無副作用成功，revision 與時間皆不變
        comp_again = self.actions.complete_step(
            ToolContext(session_id=sid, operation_id="op_comp_pen_2", expected_revision=rev),
            plan_version=1,
            step_id="step_pen_v1",
        )
        self.assertTrue(comp_again["ok"])
        self.assertEqual(comp_again["revision"], rev)
        self.assertEqual(comp_again["data"]["step"]["completed_at"], completed_at)

        # 直接確認文具盒改放書架，不覆蓋舊歷史且保留可追溯性
        direct = self.actions.confirm_item_location(
            ToolContext(session_id=sid, operation_id="op_loc_pen", expected_revision=rev),
            item_id="item_pen",
            region_id="reg_shelf",
        )
        self.assertTrue(direct["ok"])
        rev = direct["revision"]

        # 新增「課本不放抽屜」需求並保存 v2 計畫（保留已完成步驟）
        req_upd = self.tools.update_requirements(
            ToolContext(session_id=sid, operation_id="op_req_1", expected_revision=rev),
            {
                "source_text": "抽屜放不下課本",
                "entries": [
                    {
                        "requirement_id": "req_01",
                        "kind": "hard_constraint",
                        "rule": "forbidden_region",
                        "item_ids": ["item_book"],
                        "region_ids": ["reg_drawer"],
                        "value": None,
                        "source_text": "抽屜放不下課本",
                    }
                ],
                "questions": [],
            },
        )
        self.assertTrue(req_upd["ok"], req_upd)
        rev = req_upd["revision"]

        v2 = {
            "plan_id": "plan_01",
            "plan_version": 2,
            "based_on_revision": rev,
            "change_reason": "抽屜放不下改放書架",
            "assignments": [
                {
                    "item_id": "item_book",
                    "region_id": "reg_shelf",
                    "reason": "改放書架中層",
                    "fit_status": "unknown",
                },
                {
                    "item_id": "item_pen",
                    "region_id": "reg_desk",
                    "reason": "常用放桌面",
                    "fit_status": "unknown",
                },
            ],
            "steps": [
                {
                    "step_id": "step_book_v2",
                    "instruction": "確認書架空間後改放課本",
                    "item_ids": ["item_book"],
                    "target_region_id": "reg_shelf",
                    "status": "pending",
                    "completed_at": None,
                },
                {
                    "step_id": "step_pen_v1",
                    "instruction": "將文具盒整理到桌面右側",
                    "item_ids": ["item_pen"],
                    "target_region_id": "reg_desk",
                    "status": "completed",
                    "completed_at": completed_at,
                },
            ],
            "pending_confirmations": ["尚未確認書架中層容量"],
        }
        save_v2 = self.tools.save_plan(
            ToolContext(session_id=sid, operation_id="op_save_v2", expected_revision=rev),
            v2,
        )
        self.assertTrue(save_v2["ok"], save_v2)

        # 檢查歷史紀錄（計畫 2 版、需求 1 筆、位置 2 筆）
        hist = self.backend.history(sid)
        self.assertEqual(len(hist["plans"]), 2)
        self.assertEqual(len(hist["requirements_history"]), 1)
        self.assertEqual(len(hist["location_history"]), 2)

    def test_persistence_across_database_reopen(self) -> None:
        sid, rev, _ = self._bootstrap_confirmed_session()
        msg_res = self.backend.append_message(
            ToolContext(session_id=sid, operation_id="msg_1", expected_revision=rev),
            MessageRole.USER,
            "測試訊息",
            "http_req_1",
        )
        self.assertTrue(msg_res["ok"])
        rev = msg_res["revision"]

        q_res = self.backend.set_pending_questions(
            ToolContext(session_id=sid, operation_id="q_1", expected_revision=rev),
            [Question(question_id="q_1", text="需要確認嗎？", related_ids=["reg_shelf"])],
        )
        self.assertTrue(q_res["ok"])
        final_rev = q_res["revision"]

        # 關閉並重新開啟 SQLite 檔案
        self.backend.close()
        reopened = SQLiteBackend(db_path=self.db_path, images_dir=self.images_dir)
        self.backend = reopened
        state = Tools(reopened).get_session_state(ToolContext(session_id=sid))
        self.assertTrue(state["ok"])
        self.assertEqual(state["revision"], final_rev)
        self.assertEqual(len(state["data"]["messages"]), 1)
        self.assertEqual(len(state["data"]["pending_questions"]), 1)


if __name__ == "__main__":
    unittest.main()