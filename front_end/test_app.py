import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app as frontend


class AcceptanceTests(unittest.TestCase):
    def test_confirm_leaves_unknown_region_for_planner(self):
        drawer = {"region_id": "drawer", "name": "封閉抽屜", "availability": "unknown",
                  "needs_confirmation": True}
        question = {"question_id": "q1", "text": "抽屜是否可用？", "related_ids": ["drawer"]}
        scene = {
            "regions": [drawer],
            "items": [{"item_id": "book", "name": "課本", "needs_confirmation": False}],
            "questions": [question],
        }
        state = frontend.new_state()
        state.update(sid="session", revision=2, scene=scene, requirement="請規劃如何收納課本")
        clarification = {"status": "needs_input", "message": "請確認可用區域", "questions": [question]}

        with patch.object(frontend, "call", side_effect=[{"scene": scene}, clarification]) as call:
            frontend.h_confirm(state)

        confirmation = call.call_args_list[0].args[4]["scene"]
        self.assertEqual(confirmation["regions"], [drawer])
        self.assertEqual(confirmation["questions"], [question])
        self.assertEqual(state["qs"], [question])

    def test_reload_recovers_photo_and_routes_pending_reply_to_messages(self):
        state = frontend.new_state()
        state["sid"] = "session"
        snapshot = {
            "scene": {"confirmed": True, "items": [], "regions": []},
            "pending_questions": [{"question_id": "q1", "text": "書架可用嗎？", "related_ids": []}],
            "images": [{"image_id": "img_one", "mime_type": "image/jpeg"}],
            "messages": [{"role": "user", "text": "整理書桌"}],
        }
        with TemporaryDirectory() as cache, patch.object(frontend, "CACHE_DIR", cache):
            cached_chat = Path(frontend.chat_file(state["sid"]))
            cached_chat.parent.mkdir()
            cached_chat.write_text(
                json.dumps([{"role": "user", "content": {"path": str(Path(cache) / "missing.jpg")}}]),
                encoding="utf-8",
            )
            clarification = {"status": "needs_input", "message": "請補充", "questions": []}
            with patch.object(frontend, "call", side_effect=[snapshot, clarification]) as call, \
                    patch.object(frontend, "get_binary", return_value=(b"photo", "image/jpeg")) as download:
                frontend.reload_session(state)
                restored_path = Path(state["chat"][0]["content"]["path"])
                self.assertEqual(restored_path.read_bytes(), b"photo")
                self.assertEqual(state["chat"][1], {"role": "user", "content": "整理書桌"})
                frontend.h_chat(state, "可以", ())

        download.assert_called_once_with("/sessions/session/images/img_one")
        self.assertEqual(call.call_args.args[3], "/sessions/session/messages")
