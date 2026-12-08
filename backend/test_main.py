"""
backend/test_main.py - FastAPI HTTP 整合層端到端自動化驗收測試
驗證 /api/v1 路由、首次展示完整劇本、錯誤碼映射、去重與 Agent 失敗降級。
"""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from backend.main import MockAgent, app, configure_runtime
from backend.storage import SQLiteBackend

FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 128


class FailingAgent(MockAgent):
    """模擬模型服務中斷，驗證 HTTP 錯誤轉換策略。"""

    def analyze_scene(self, session_id, images, image_bytes_map, user_message, *, request_id=None):
        raise RuntimeError("model unavailable during analysis")

    def create_plan(self, tools_client, session_id, request_id, expected_revision, user_message):
        raise RuntimeError("model unavailable during planning")

    def handle_message(self, tools_client, session_id, request_id, expected_revision, user_message):
        raise RuntimeError("model unavailable during chat")


class TestMainAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.backend = SQLiteBackend(
            db_path=Path(self.tmp_dir.name) / "api_test.db",
            images_dir=Path(self.tmp_dir.name) / "images",
        )
        configure_runtime(self.backend, MockAgent())
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.backend.close()
        self.tmp_dir.cleanup()

    def test_download_image_after_restart_only_within_its_session(self) -> None:
        sid = self.client.post("/api/v1/sessions", json={"request_id": "req_owner"}).json()["session_id"]
        other_sid = self.client.post("/api/v1/sessions", json={"request_id": "req_other"}).json()["session_id"]
        images_path = f"/api/v1/sessions/{sid}/images"
        upload = self.client.post(
            images_path,
            data={"request_id": "req_upload", "expected_revision": "0"},
            files={"files": ("desk.jpg", FAKE_JPEG, "image/jpeg")},
        )
        self.assertEqual(upload.status_code, 201, upload.text)
        image_id = upload.json()["images"][0]["image_id"]
        self.backend.close()
        self.backend = SQLiteBackend(
            db_path=Path(self.tmp_dir.name) / "api_test.db",
            images_dir=Path(self.tmp_dir.name) / "images",
        )
        configure_runtime(self.backend, MockAgent())

        download = self.client.get(f"{images_path}/{image_id}")
        self.assertEqual(download.status_code, 200, download.text)
        self.assertEqual(download.headers["content-type"], "image/jpeg")
        self.assertEqual(download.headers["cache-control"], "no-store")
        self.assertEqual(download.content, FAKE_JPEG)

        for path in (f"/api/v1/sessions/{other_sid}/images/{image_id}", f"{images_path}/img_unknown"):
            with self.subTest(path=path):
                missing = self.client.get(path)
                self.assertEqual(missing.status_code, 404)
                self.assertEqual(missing.json()["error"]["code"], "IMAGE_NOT_FOUND")

    def test_full_demo_workflow_end_to_end(self) -> None:
        # 1. 建立 session（含重播驗證）
        res = self.client.post("/api/v1/sessions", json={"request_id": "req_1"})
        self.assertEqual(res.status_code, 201)
        sid = res.json()["session_id"]
        self.assertEqual(res.json()["revision"], 0)

        replay_ses = self.client.post("/api/v1/sessions", json={"request_id": "req_1"})
        self.assertEqual(replay_ses.status_code, 201)
        self.assertEqual(replay_ses.json()["session_id"], sid)

        # 2. 上傳圖片
        up = self.client.post(
            f"/api/v1/sessions/{sid}/images",
            data={"request_id": "req_2", "expected_revision": "0"},
            files=[("files", ("desk.jpg", FAKE_JPEG, "image/jpeg"))],
        )
        self.assertEqual(up.status_code, 201, up.text)
        rev = up.json()["revision"]
        img_id = up.json()["images"][0]["image_id"]

        # 3. 照片分析（含重播與內容衝突驗證）
        ana_body = {
            "request_id": "req_3",
            "expected_revision": rev,
            "image_ids": [img_id],
            "user_message": "幫我分析書桌",
        }
        ana = self.client.post(f"/api/v1/sessions/{sid}/analysis", json=ana_body)
        self.assertEqual(ana.status_code, 200, ana.text)
        scene = ana.json()["scene"]
        self.assertFalse(scene["confirmed"])
        rev = ana.json()["revision"]

        ana_replay = self.client.post(f"/api/v1/sessions/{sid}/analysis", json=ana_body)
        self.assertEqual(ana_replay.status_code, 200)
        self.assertEqual(ana_replay.json()["revision"], rev)

        ana_conflict = self.client.post(
            f"/api/v1/sessions/{sid}/analysis",
            json={**ana_body, "user_message": "不同訊息"},
        )
        self.assertEqual(ana_conflict.status_code, 409)
        self.assertEqual(ana_conflict.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # 4. 場景未確認時不可直接建立計畫
        early_plan = self.client.post(
            f"/api/v1/sessions/{sid}/plans",
            json={
                "request_id": "req_early_plan",
                "expected_revision": rev,
                "user_message": "開始規劃",
            },
        )
        self.assertEqual(early_plan.status_code, 409)
        self.assertEqual(early_plan.json()["error"]["code"], "SCENE_NOT_CONFIRMED")

        # 場景未確認時呼叫 /messages -> 回 needs_input 不得建立計畫
        early_msg = self.client.post(
            f"/api/v1/sessions/{sid}/messages",
            json={
                "request_id": "req_early_msg",
                "expected_revision": rev,
                "user_message": "幫我規劃一下",
            },
        )
        self.assertEqual(early_msg.status_code, 200)
        self.assertEqual(early_msg.json()["status"], "needs_input")
        rev = early_msg.json()["revision"]

        # 5. 確認場景（順便修改物品名稱，保留原 item_id）
        book_id = scene["items"][0]["item_id"]
        scene["items"][0]["name"] = "微積分課本"
        conf = self.client.put(
            f"/api/v1/sessions/{sid}/scene/confirmation",
            json={"request_id": "req_4", "expected_revision": rev, "scene": scene},
        )
        self.assertEqual(conf.status_code, 200, conf.text)
        self.assertTrue(conf.json()["scene"]["confirmed"])
        self.assertEqual(conf.json()["scene"]["items"][0]["item_id"], book_id)
        rev = conf.json()["revision"]

        # 6. 建立第一版收納計畫
        plan_res = self.client.post(
            f"/api/v1/sessions/{sid}/plans",
            json={
                "request_id": "req_5",
                "expected_revision": rev,
                "user_message": "文具盒每天用",
            },
        )
        self.assertEqual(plan_res.status_code, 200, plan_res.text)
        plan_v1 = plan_res.json()["plan"]
        self.assertEqual(plan_res.json()["status"], "plan_ready")
        self.assertEqual(plan_v1["plan_version"], 1)
        rev = plan_res.json()["revision"]

        # 已存在計畫不可再打 /plans
        dup_plan = self.client.post(
            f"/api/v1/sessions/{sid}/plans",
            json={
                "request_id": "req_5b",
                "expected_revision": rev,
                "user_message": "重做一次",
            },
        )
        self.assertEqual(dup_plan.status_code, 409)
        self.assertEqual(dup_plan.json()["error"]["code"], "PLAN_ALREADY_EXISTS")

        # 7. 查詢物品位置（尚未確認 -> location 為 null、有 suggested_region_id）
        loc_get = self.client.get(f"/api/v1/sessions/{sid}/items/{book_id}/location")
        self.assertEqual(loc_get.status_code, 200)
        self.assertIsNone(loc_get.json()["location"])
        self.assertIsNotNone(loc_get.json()["suggested_region_id"])

        # 8. 完成無關步驟（文具盒）
        pen_step = next(s for s in plan_v1["steps"] if book_id not in s["item_ids"])
        comp = self.client.post(
            f"/api/v1/sessions/{sid}/steps/{pen_step['step_id']}/completion",
            json={
                "request_id": "req_6",
                "expected_revision": rev,
                "plan_version": 1,
            },
        )
        self.assertEqual(comp.status_code, 200, comp.text)
        self.assertEqual(comp.json()["step"]["status"], "completed")
        self.assertEqual(len(comp.json()["locations"]), 1)
        pen_completed_at = comp.json()["step"]["completed_at"]
        rev = comp.json()["revision"]

        # 9. 回報「第一層抽屜放不下」-> 產出 v2 計畫且保留已完成步驟
        fb = self.client.post(
            f"/api/v1/sessions/{sid}/messages",
            json={
                "request_id": "req_7",
                "expected_revision": rev,
                "user_message": "第一層抽屜放不下，請改放書架中層",
            },
        )
        self.assertEqual(fb.status_code, 200, fb.text)
        self.assertEqual(fb.json()["status"], "plan_ready")
        plan_v2 = fb.json()["plan"]
        self.assertEqual(plan_v2["plan_version"], 2)
        rev = fb.json()["revision"]

        kept_pen_step = next(
            s for s in plan_v2["steps"] if s["step_id"] == pen_step["step_id"]
        )
        self.assertEqual(kept_pen_step["status"], "completed")
        self.assertEqual(kept_pen_step["completed_at"], pen_completed_at)

        book_step_v2 = next(s for s in plan_v2["steps"] if book_id in s["item_ids"])
        self.assertEqual(book_step_v2["status"], "pending")

        # 10. 直接確認課本位置（不自動完成對應步驟）
        shelf_id = next(r["region_id"] for r in scene["regions"] if "書架" in r["name"])
        loc_conf = self.client.post(
            f"/api/v1/sessions/{sid}/locations/confirmations",
            json={
                "request_id": "req_8",
                "expected_revision": rev,
                "item_id": book_id,
                "region_id": shelf_id,
            },
        )
        self.assertEqual(loc_conf.status_code, 200, loc_conf.text)
        self.assertEqual(loc_conf.json()["location"]["source"], "user_confirmation")
        self.assertIsNone(loc_conf.json()["location"]["step_id"])
        rev = loc_conf.json()["revision"]

        # 驗證課本步驟仍為 pending
        session_snap = self.client.get(f"/api/v1/sessions/{sid}")
        self.assertEqual(session_snap.status_code, 200)
        snap_book_step = next(
            s
            for s in session_snap.json()["current_plan"]["steps"]
            if book_id in s["item_ids"]
        )
        self.assertEqual(snap_book_step["status"], "pending")

        # 11. 透過對話詢問課本位置
        ask = self.client.post(
            f"/api/v1/sessions/{sid}/messages",
            json={
                "request_id": "req_9",
                "expected_revision": rev,
                "user_message": "微積分課本在哪裡？",
            },
        )
        self.assertEqual(ask.status_code, 200, ask.text)
        self.assertEqual(ask.json()["status"], "answered")
        self.assertEqual(ask.json()["location"]["region_id"], shelf_id)

    def test_error_codes_and_agent_failure_handling(self) -> None:
        # 404 不存在的 session
        r404 = self.client.get("/api/v1/sessions/session_missing")
        self.assertEqual(r404.status_code, 404)
        self.assertEqual(r404.json()["error"]["code"], "SESSION_NOT_FOUND")

        # 400 缺少必填欄位
        r400 = self.client.post("/api/v1/sessions", json={})
        self.assertEqual(r400.status_code, 400)
        self.assertEqual(r400.json()["error"]["code"], "INVALID_REQUEST")

        sid = self.client.post("/api/v1/sessions", json={"request_id": "e1"}).json()[
            "session_id"
        ]

        # 415 不支援的圖片內容
        r415 = self.client.post(
            f"/api/v1/sessions/{sid}/images",
            data={"request_id": "e2", "expected_revision": "0"},
            files=[("files", ("fake.jpg", b"plain text", "image/jpeg"))],
        )
        self.assertEqual(r415.status_code, 415)
        self.assertEqual(r415.json()["error"]["code"], "UNSUPPORTED_IMAGE_TYPE")

        # 409 版本衝突（帶 current_revision）
        r409 = self.client.post(
            f"/api/v1/sessions/{sid}/images",
            data={"request_id": "e3", "expected_revision": "99"},
            files=[("files", ("ok.jpg", FAKE_JPEG, "image/jpeg"))],
        )
        self.assertEqual(r409.status_code, 409)
        self.assertEqual(r409.json()["error"]["code"], "REVISION_CONFLICT")
        self.assertEqual(r409.json()["error"]["details"]["current_revision"], 0)

        # 上傳合法圖片後切換為 FailingAgent，驗證錯誤降級策略
        up = self.client.post(
            f"/api/v1/sessions/{sid}/images",
            data={"request_id": "e4", "expected_revision": "0"},
            files=[("files", ("ok.jpg", FAKE_JPEG, "image/jpeg"))],
        )
        img_id = up.json()["images"][0]["image_id"]
        rev = up.json()["revision"]

        configure_runtime(self.backend, FailingAgent())

        # /analysis 模型異常 -> HTTP 503
        fail_ana = self.client.post(
            f"/api/v1/sessions/{sid}/analysis",
            json={
                "request_id": "e5",
                "expected_revision": rev,
                "image_ids": [img_id],
                "user_message": "分析書桌",
            },
        )
        self.assertEqual(fail_ana.status_code, 503)
        self.assertEqual(fail_ana.json()["error"]["code"], "SERVICE_UNAVAILABLE")

        # /messages 模型異常 -> HTTP 200 + status=failed（不丟 500）
        latest_rev = self.client.get(f"/api/v1/sessions/{sid}").json()["revision"]
        fail_msg = self.client.post(
            f"/api/v1/sessions/{sid}/messages",
            json={
                "request_id": "e6",
                "expected_revision": latest_rev,
                "user_message": "測試失敗降級",
            },
        )
        self.assertEqual(fail_msg.status_code, 200)
        self.assertEqual(fail_msg.json()["status"], "failed")
        self.assertEqual(fail_msg.json()["error"]["code"], "MODEL_UNAVAILABLE")
        self.assertTrue(fail_msg.json()["error"]["retryable"])


if __name__ == "__main__":
    unittest.main()
