import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from google.genai import types
from PIL import Image

from backend.main import app, configure_runtime
from backend.agent_adapter import HybridAgent
from backend.storage import SQLiteBackend
from help_me_tidy.demo import feedback_demo_scene
from help_me_tidy.planning import Requirements, create_plan
from help_me_tidy.tools import ToolContext, Tools


def png(color):
    with BytesIO() as buffer:
        Image.new("RGB", (320, 320), color).save(buffer, format="PNG")
        return buffer.getvalue()


def tool(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


def reply(status, message, *, questions=(), item=None):
    return types.Part(text=json.dumps({
        "status": status, "message": message, "questions": list(questions), "location_item_id": item,
    }, ensure_ascii=False))


class ScriptedGemini:
    def __init__(self, *parts):
        self.models = self
        self.parts = iter(parts)
        self.requests = []

    def generate_content(self, **kwargs):
        self.requests.append(list(kwargs["contents"]))
        part = next(self.parts)
        if isinstance(part, Exception):
            raise part
        return types.GenerateContentResponse(candidates=[types.Candidate(
            content=types.Content(role="model", parts=[part]), finish_reason="STOP",
        )])


class GeminiHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = SQLiteBackend(Path(directory.name) / "test.db", Path(directory.name) / "images")
        self.addCleanup(self.storage.close)
        configure_runtime(self.storage, HybridAgent())
        self.http = TestClient(app)
        self.addCleanup(self.http.close)

    def post_turn(self, path, route, revision, message, request_id):
        response = self.http.post(f"{path}/{route}", json={
            "request_id": request_id, "expected_revision": revision, "user_message": message,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def upload_photos(self):
        sid = self.http.post("/api/v1/sessions", json={"request_id": "create"}).json()["session_id"]
        path = f"/api/v1/sessions/{sid}"
        uploaded = self.http.post(path + "/images", data={"request_id": "upload", "expected_revision": 0}, files=[
            ("files", ("desk.png", png("red"), "image/png")),
            ("files", ("shelf.png", png("blue"), "image/png")),
        ]).json()
        return path, {
            "request_id": "analyze", "expected_revision": uploaded["revision"],
            "image_ids": [image["image_id"] for image in uploaded["images"]], "user_message": "房間資訊",
        }

    def test_followup_uses_pending_question_and_prior_constraints(self):
        scene = feedback_demo_scene()
        session = self.storage.create_session(scene)["data"]["session_id"]
        path = f"/api/v1/sessions/{session}"
        original = "課本想放書架中層，計算機別進抽屜"
        question = {"question_id": "shelf_question", "text": "書架中層是否可用？",
                    "related_ids": ["region_shelf"]}
        model = ScriptedGemini(
            reply("needs_input", "請確認書架中層有沒有開放。", questions=[question]),
            tool("apply_planning_input", region_updates=[{
                "region_id": "region_shelf", "availability": "available", "source_text": "可以",
                "question_id": "shelf_question",
            }], requirements=[
                {"kind": "preference", "rule": "required_region", "item_ids": ["item_book"],
                 "region_ids": ["region_shelf"], "source_text": "課本想放書架中層"},
                {"kind": "hard_constraint", "rule": "forbidden_region", "item_ids": ["item_calculator"],
                 "region_ids": ["region_drawer"], "source_text": "計算機別進抽屜"},
            ]),
            reply("plan_ready", "書架中層可用，已把課本安排到那裡。"),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            first = self.post_turn(path, "plans", 0, original, "initial")
            self.assertEqual(first["status"], "needs_input", first)
            latest = self.http.get(path).json()
            result = self.post_turn(path, "messages", latest["revision"], "可以", "followup")
        self.assertEqual(result["status"], "plan_ready", result)
        self.assertEqual(len(model.requests), 3)
        text = model.requests[1][0].parts[0].text
        self.assertIn(original, text)
        self.assertIn("shelf_question", text)
        assignments = {a["item_id"]: a["region_id"] for a in result["plan"]["assignments"]}
        self.assertEqual(assignments["item_book"], "region_shelf")
        self.assertNotEqual(assignments["item_calculator"], "region_drawer")
        self.assertEqual(self.http.get(path).json()["pending_questions"], [])

    def test_lookup_grounds_confirmed_suggested_and_missing_positions(self):
        scene = feedback_demo_scene()
        path = f"/api/v1/sessions/{self.storage.create_session(scene)['data']['session_id']}"
        model = ScriptedGemini(
            tool("apply_planning_input"),
            reply("plan_ready", "已建立計畫。"),
            tool("lookup_item_location", item_id="item_book"),
            reply("answered", "課本已放在抽屜。", item="item_book"),
            tool("lookup_item_location", item_id="item_calculator"),
            reply("answered", "計算機放在書架中層。", item="item_calculator"),
            tool("lookup_item_location", item_id="item_calculator"),
            reply("answered", "鑰匙在書架中層。", item="item_calculator"),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            plan = self.post_turn(path, "plans", 0, "幫我安排收納", "plan")
            self.assertEqual(plan["status"], "plan_ready", plan)
            location = self.http.post(path + "/locations/confirmations", json={
                "request_id": "confirm_location", "expected_revision": plan["revision"],
                "item_id": "item_calculator", "region_id": "region_right",
            }).json()
            suggested = self.post_turn(path, "messages", location["revision"], "課本在哪裡？", "suggested")
            found = self.post_turn(path, "messages", suggested["revision"], "計算機在哪裡？", "found")
            missing = self.post_turn(path, "messages", found["revision"], "鑰匙在哪裡？", "missing")
        self.assertIsNone(suggested["location"], suggested)
        self.assertIn("尚未確認移動", suggested["message"])
        self.assertEqual(found["location"]["region_id"], "region_right")
        self.assertIsNone(missing["location"], missing)
        self.assertEqual(missing["message"], "沒有此物品紀錄。")

    def test_region_tool_cannot_turn_a_negative_answer_into_confirmation(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        question = {"question_id": "shelf_question", "text": "書架中層是否可用？",
                    "related_ids": ["region_shelf"]}
        model = ScriptedGemini(
            reply("needs_input", "請確認書架中層。", questions=[question]),
            tool("apply_planning_input", region_updates=[{
                "region_id": "region_shelf", "availability": "available",
                "source_text": "可以", "question_id": "shelf_question",
            }]),
            reply("needs_input", "請提供另一個區域。", questions=[{
                "question_id": "alternative", "text": "哪個替代區域可用？", "related_ids": [],
            }]),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            pending = self.post_turn(path, "plans", 0, "課本想放書架", "initial")
            followed = self.post_turn(path, "messages", pending["revision"], "不可以", "negative")
        self.assertEqual(followed["status"], "needs_input", followed)
        envelope = model.requests[2][-1].parts[0].function_response.response
        self.assertEqual(envelope["error"]["code"], "INVALID_EVIDENCE")
        state = self.http.get(path).json()
        shelf = next(r for r in state["scene"]["regions"] if r["region_id"] == "region_shelf")
        self.assertEqual(shelf["availability"], "unknown")

    def test_affirmative_reply_can_resolve_one_explicit_availability_question(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        question = {"question_id": "shelf", "text": "書架中層是否可用？", "related_ids": ["region_shelf"]}
        model = ScriptedGemini(
            reply("needs_input", "還有一個區域尚待確認。", questions=[question]),
            tool("apply_planning_input", region_updates=[{
                "region_id": "region_shelf", "availability": "available", "source_text": "對",
            }]),
            reply("plan_ready", "書架中層已確認可用，計畫已建立。"),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            waiting = self.post_turn(path, "plans", 0, "幫我整理書桌", "initial")
            result = self.post_turn(path, "messages", waiting["revision"], "對", "confirm")
        self.assertEqual(result["status"], "plan_ready", result)
        state = self.http.get(path).json()
        shelf = next(r for r in state["scene"]["regions"] if r["region_id"] == "region_shelf")
        self.assertEqual(shelf["availability"], "available")
        self.assertFalse(state["pending_questions"])

    def test_exhausted_reference_corrections_return_a_user_action(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        message = "課本改放右邊吧"
        attempts = [
            tool("apply_planning_input", requirements=[{
                "kind": "hard_constraint", "rule": "required_region", "item_ids": ["item_book"],
                "region_ids": [unknown], "source_text": message,
            }]) for unknown in ("unregistered_1", "unregistered_2", "unregistered_3")
        ]
        model = ScriptedGemini(tool("apply_planning_input"), reply("plan_ready", "已建立計畫。"), *attempts)
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            initial = self.post_turn(path, "plans", 0, "幫我整理書桌", "initial")
            result = self.post_turn(path, "messages", initial["revision"], message, "correct")
        self.assertEqual(result["status"], "needs_input", result)
        self.assertIn("已登錄", result["questions"][0]["text"])
        self.assertIn("桌面右側", result["questions"][0]["text"])
        self.assertIsNone(result["error"])
        self.assertEqual(self.http.get(path).json()["current_plan"], initial["plan"])

    def test_feedback_saves_one_revision_and_preserves_completed_step(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        message = "第一層抽屜放不下課本，書架中層可用"
        model = ScriptedGemini(
            tool("apply_planning_input"),
            reply("plan_ready", "已建立計畫。"),
            tool("apply_planning_input", fit_feedback={
                "item_id": "item_book", "source_region_id": "region_drawer",
                "available_region_id": "region_shelf", "source_text": message,
            }),
            reply("plan_ready", "課本改放書架中層。"),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            initial = self.post_turn(path, "plans", 0, "幫我安排收納", "plan")
            self.assertEqual(initial["status"], "plan_ready", initial)
            step = next(s for s in initial["plan"]["steps"] if s["item_ids"] == ["item_calculator"])
            done = self.http.post(path + f"/steps/{step['step_id']}/completion", json={
                "request_id": "complete", "expected_revision": initial["revision"], "plan_version": 1,
            }).json()
            updated = self.post_turn(path, "messages", done["revision"], message, "feedback")
            replay = self.post_turn(path, "messages", done["revision"], message, "feedback")
        self.assertEqual(updated["status"], "plan_ready", updated)
        self.assertEqual(updated, replay)
        self.assertEqual(len(model.requests), 4)
        latest = self.http.get(path).json()["current_plan"]
        self.assertEqual(latest["plan_version"], 2)
        self.assertEqual(next(s for s in latest["steps"] if s["step_id"] == step["step_id"]), done["step"])
        moved = next(a for a in latest['assignments'] if a['item_id'] == 'item_book')
        self.assertEqual(moved['region_id'], 'region_shelf')
        self.assertIn('你回報「第一層抽屜」放不下', moved['reason'])
        self.assertEqual(next(p for p in latest['placements'] if p['item_id'] == 'item_book')['region_id'], 'region_shelf')
        old_cell = next(p for p in initial['plan']['placements'] if p['item_id'] == 'item_calculator')
        self.assertIn(old_cell, latest['placements'])

    def test_layout_save_replays_and_keeps_completed_anchors(self):
        scene = feedback_demo_scene()
        for item, name in zip(scene.items, ('筆電', '平板')):
            item.name = name
            item.observed_region_id = 'region_right'
        scene.items.append(scene.items[0].model_copy(update={'item_id': 'item_bottle', 'name': '水壺'}))
        path = f"/api/v1/sessions/{self.storage.create_session(scene)['data']['session_id']}"
        message = '水壺每天用'
        model = ScriptedGemini(
            tool('apply_planning_input', requirements=[{
                'kind': 'usage', 'rule': 'usage_frequency', 'item_ids': ['item_bottle'],
                'value': 'daily', 'source_text': message,
            }], layout_hints=[
                {'item_id': 'item_book', 'reference_item_id': 'item_calculator', 'relation': 'near'},
                {'item_id': 'item_bottle', 'reference_item_id': 'item_book', 'relation': 'separate'},
                {'item_id': 'item_book', 'reference_item_id': 'unregistered', 'relation': 'near'},
            ]),
            reply('plan_ready', '已建立計畫。'),
        )
        with patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key'}), patch(
            'backend.agent_adapter.gemini_client', return_value=model
        ):
            initial = self.post_turn(path, 'plans', 0, message, 'layout-initial')
        self.assertEqual(initial['status'], 'plan_ready', initial)
        plan = initial['plan']
        positions = {p['item_id']: p for p in plan['placements']}
        self.assertEqual(positions['item_bottle']['row'], 2)
        self.assertEqual(positions['item_bottle']['basis'], 'daily_access')
        self.assertNotIn('basis', positions['item_calculator'])
        tablet = next(a for a in plan['assignments'] if a['item_id'] == 'item_calculator')
        self.assertIn('原本就在「桌面右側」', tablet['reason'])
        self.assertIn('筆電', plan['steps'][1]['instruction'])
        anchor = plan['steps'][0]
        done = self.http.post(path + f"/steps/{anchor['step_id']}/completion", json={
            'request_id': 'layout-complete', 'expected_revision': initial['revision'], 'plan_version': 1,
        }).json()
        endpoint = path + '/plans/layout'
        body = {'request_id': 'layout-save', 'expected_revision': done['revision'],
                'plan_version': 1, 'region_id': 'region_right', 'placements': [
                    {**positions['item_calculator'], 'row': 0, 'column': 2}, positions['item_bottle'],
                ]}
        locked = self.http.patch(endpoint, json={**body, 'request_id': 'layout-locked',
                                                  'placements': [*body['placements'], positions['item_book']]})
        self.assertEqual(locked.status_code, 400)
        invalid = self.http.patch(endpoint, json={**body, 'request_id': 'layout-invalid',
                                                  'placements': [{**body['placements'][0], 'row': 3}]})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()["error"]["code"], "INVALID_REQUEST")
        saved = self.http.patch(endpoint, json=body)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json(), self.http.patch(endpoint, json=body).json())
        self.assertEqual(self.http.patch(endpoint, json={**body, 'request_id': 'layout-stale'}).status_code, 409)
        current = self.http.get(path).json()['current_plan']
        self.assertEqual(current, saved.json()['plan'])
        self.assertEqual(current['plan_version'], 2)
        saved_positions = {p['item_id']: p for p in current['placements']}
        self.assertEqual(saved_positions['item_calculator']['basis'], 'manual')
        self.assertEqual(saved_positions['item_bottle'], positions['item_bottle'])
        self.assertEqual(current['assignments'], plan['assignments'])
        no_op = self.http.patch(endpoint, json={
            **body, 'request_id': 'layout-no-op', 'expected_revision': saved.json()['revision'],
            'plan_version': 2, 'placements': [
                {**saved_positions[item], 'basis': 'rare_storage'} for item in ('item_calculator', 'item_bottle')
            ],
        })
        self.assertEqual(no_op.status_code, 200, no_op.text)
        self.assertEqual(no_op.json()['revision'], saved.json()['revision'])
        self.assertEqual(no_op.json()['plan'], current)
        message = '水壺很少用'
        new_model = ScriptedGemini(tool('apply_planning_input', requirements=[{
            'kind': 'usage', 'rule': 'usage_frequency', 'item_ids': ['item_bottle'],
            'value': 'rarely', 'source_text': message,
        }]), reply('plan_ready', '已更新整理計畫。'))
        with patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key'}), patch(
            'backend.agent_adapter.gemini_client', return_value=new_model
        ):
            revised = self.post_turn(path, 'messages', saved.json()['revision'], message, 'layout-usage-change')
        self.assertEqual(revised['status'], 'plan_ready', revised)
        new_positions = {p['item_id']: p for p in revised['plan']['placements']}
        self.assertEqual(new_positions['item_bottle']['row'], positions['item_bottle']['row'])
        self.assertNotIn('basis', new_positions['item_bottle'])
        self.assertEqual(new_positions['item_calculator'], saved_positions['item_calculator'])
        self.assertEqual(current['steps'][0], done['step'])
        self.assertIn('右後側', current['steps'][1]['instruction'])
        self.assertNotEqual(current['steps'][1]['step_id'], plan['steps'][1]['step_id'])

    def test_legacy_plan_can_save_layout_without_assigning_a_completed_item_a_cell(self):
        scene = feedback_demo_scene()
        scene.items[0].observed_region_id = scene.items[1].observed_region_id
        sid = self.storage.create_session(scene)['data']['session_id']
        path = f'/api/v1/sessions/{sid}'
        legacy = create_plan(scene, Requirements(source_text='整理桌面', entries=[], questions=[])).plan
        context = ToolContext(session_id=sid, operation_id='legacy-plan', expected_revision=0)
        plan = Tools(self.storage).save_plan(context, legacy.model_dump())
        self.assertTrue(plan['ok'], plan)
        step = plan['data']['plan']['steps'][0]
        done = self.http.post(path + f"/steps/{step['step_id']}/completion", json={
            'request_id': 'legacy-complete', 'expected_revision': plan['revision'], 'plan_version': 1,
        }).json()
        response = self.http.patch(path + '/plans/layout', json={
            'request_id': 'legacy-layout', 'expected_revision': done['revision'],
            'plan_version': 1, 'region_id': 'region_right', 'placements': [
                {'item_id': 'item_calculator', 'region_id': 'region_right', 'row': 2, 'column': 2},
            ],
        })
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()['plan']
        self.assertEqual(updated['steps'][0], done['step'])
        self.assertIn('右前側', updated['steps'][1]['instruction'])
        self.assertEqual([p['item_id'] for p in updated['placements']], ['item_calculator'])
        self.assertEqual(updated['placements'][0]['basis'], 'manual')

    def test_deleting_layout_anchor_refreshes_dependent_steps(self):
        scene = feedback_demo_scene()
        scene.items[0].observed_region_id = scene.items[1].observed_region_id
        path = f"/api/v1/sessions/{self.storage.create_session(scene)['data']['session_id']}"
        model = ScriptedGemini(tool('apply_planning_input'), reply('plan_ready', '已建立計畫。'))
        with patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key'}), patch(
            'backend.agent_adapter.gemini_client', return_value=model
        ):
            initial = self.post_turn(path, 'plans', 0, '整理桌面', 'delete-layout-initial')
        self.assertIn('課本', initial['plan']['steps'][1]['instruction'])
        response = self.http.post(path + '/items/item_book/delete', json={
            'request_id': 'delete-layout-anchor', 'expected_revision': initial['revision'],
        })
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.http.get(path).json()['current_plan']
        self.assertEqual(saved['plan_version'], 2)
        self.assertEqual([p['item_id'] for p in saved['placements']], ['item_calculator'])
        self.assertNotIn('課本', saved['steps'][0]['instruction'])

    def test_timeout_preserves_pending_question_and_conversation(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        question = {"question_id": "shelf_question", "text": "書架中層是否可用？",
                    "related_ids": ["region_shelf"]}
        model = ScriptedGemini(reply("needs_input", "請確認書架中層。", questions=[question]),
                              TimeoutError(), TimeoutError(), TimeoutError())
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model), \
                patch("help_me_tidy.execution.time.sleep"):
            pending = self.post_turn(path, "plans", 0, "課本想放書架", "initial")
            failed = self.post_turn(path, "messages", pending["revision"], "可以", "followup")
        self.assertEqual(failed["status"], "failed", failed)
        self.assertEqual(failed["error"]["code"], "MODEL_TIMEOUT")
        self.assertTrue(failed["error"]["retryable"])
        self.assertEqual(len(model.requests), 4)
        state = self.http.get(path).json()
        self.assertEqual(state["pending_questions"], [question])
        self.assertTrue(any(m["role"] == "user" and m["text"] == "可以" for m in state["messages"]))

    def test_bare_fit_feedback_does_not_choose_an_item(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        model = ScriptedGemini(
            tool("apply_planning_input"),
            reply("plan_ready", "已建立計畫。"),
            tool("apply_planning_input", fit_feedback={
                "item_id": "item_book", "source_region_id": "region_drawer", "source_text": "放不下",
            }),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            first = self.post_turn(path, "plans", 0, "幫我安排收納", "initial")
            result = self.post_turn(path, "messages", first["revision"], "放不下", "ambiguous")
        self.assertEqual(result["status"], "needs_input", result)
        self.assertIn("哪個物品", result["questions"][0]["text"])
        self.assertEqual(self.http.get(path).json()["current_plan"], first["plan"])

    def test_unresolved_fit_reply_remains_actionable(self):
        scene = feedback_demo_scene()
        scene.regions = [r for r in scene.regions if r.region_id == "region_drawer"]
        scene.questions = []
        for item in scene.items:
            item.observed_region_id = "region_drawer"
        path = f"/api/v1/sessions/{self.storage.create_session(scene)['data']['session_id']}"
        message = "課本放不下第一層抽屜"
        fit = {"item_id": "item_book", "source_region_id": "region_drawer", "source_text": message}
        model = ScriptedGemini(
            tool("apply_planning_input"),
            reply("plan_ready", "已建立計畫。"),
            tool("apply_planning_input", fit_feedback=fit),
            tool("apply_planning_input", fit_feedback=fit),
            tool("apply_planning_input", fit_feedback=fit),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            first = self.post_turn(path, "plans", 0, "幫我安排收納", "initial")
            pending = self.post_turn(path, "messages", first["revision"], message, "fit")
            follow_up = self.post_turn(path, "messages", pending["revision"], "對", "answer")
        self.assertEqual(pending["status"], "needs_input", pending)
        self.assertEqual(follow_up["status"], "needs_input", follow_up)
        self.assertEqual(follow_up["questions"], pending["questions"])
        self.assertEqual(self.http.get(path).json()["current_plan"], first["plan"])

    def test_edit_reports_and_unknown_regions_do_not_claim_writes(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        model = ScriptedGemini(
            tool("apply_planning_input"),
            reply("plan_ready", "已建立計畫。"),
            reply("answered", "已新增上方木架。"),
            reply("needs_input", "請選可用區域。", questions=[{
                "question_id": "book_target", "text": "課本可以改放哪個區域？", "related_ids": ["item_book"],
            }]),
            reply("answered", "已封存課本。"),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            first = self.post_turn(path, "plans", 0, "幫我安排收納", "initial")
            shelf = self.post_turn(path, "messages", first["revision"], "補充可用區域：上方木架", "shelf")
            pending = self.post_turn(path, "messages", shelf["revision"], "我希望改放課本", "pending")
            self.assertEqual(pending["status"], "needs_input")
            removed = self.post_turn(path, "messages", pending["revision"], "課本壞掉了，我從抽屜移除了", "removed")
        self.assertIn("上方木架", shelf["message"])
        self.assertIn("尚未登錄", shelf["message"])
        self.assertIn("物品清單", removed["message"])
        self.assertNotIn("已封存", removed["message"])
        state = self.http.get(path).json()
        self.assertEqual(state["current_plan"], first["plan"])
        self.assertEqual(state["pending_questions"], [])

    def test_question_only_reply_does_not_claim_to_have_saved_an_edit(self):
        path = f"/api/v1/sessions/{self.storage.create_session(feedback_demo_scene())['data']['session_id']}"
        text = "課本可以改放哪個區域？"
        clarification = {"question_id": "target", "text": text, "related_ids": ["item_book"]}
        model = ScriptedGemini(
            tool("apply_planning_input"),
            reply("plan_ready", "已建立計畫。"),
            reply("needs_input", f"已將課本排除在原區域之外。{text}", questions=[clarification]),
        )
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=model):
            first = self.post_turn(path, "plans", 0, "幫我安排收納", "initial")
            result = self.post_turn(path, "messages", first["revision"], "我不想把課本放回去了", "change")
        self.assertEqual(result["status"], "needs_input", result)
        self.assertNotIn("已將課本排除", result["message"])
        self.assertNotIn(text, result["message"])
        self.assertEqual(result["questions"], [clarification])

    def test_analysis_sends_all_selected_photos_and_preserves_ids(self):
        path, request = self.upload_photos()
        scene = {"image_ids": ["input_image"], "confirmed": False,
                 "items": [], "regions": [], "questions": [], "relations": []}
        parts = []

        def generate(**kwargs):
            parts.extend(kwargs["contents"])
            return SimpleNamespace(text=json.dumps(scene))

        fake_client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=fake_client):
            result = self.http.post(path + "/analysis", json=request)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["scene"]["image_ids"], request["image_ids"])
        self.assertEqual(len([part for part in parts if getattr(part, "inline_data", None)]), 2)

    def test_files_api_cleanup_and_retry_after_analyze_failure(self):
        path, request = self.upload_photos()
        uploaded, deleted, parts = [], [], []
        scene = {"image_ids": ["input_image"], "confirmed": False,
                 "items": [], "regions": [], "questions": [], "relations": []}

        def upload(*, file, config):
            self.assertTrue(file.read().startswith(b"\x89PNG"))
            uploaded.append(config.name)
            return SimpleNamespace(name=config.name, uri=f"https://example.invalid/{config.name}")

        def delete(*, name, config):
            deleted.append(name)

        def generate(**kwargs):
            parts.extend(kwargs["contents"])
            if len(uploaded) == 2:
                raise TimeoutError("mock model outage")
            return SimpleNamespace(text=json.dumps(scene))

        fake = SimpleNamespace(models=SimpleNamespace(generate_content=generate),
                               files=SimpleNamespace(upload=upload, delete=delete))
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.agent_adapter.genai.Client", return_value=fake), \
                patch("help_me_tidy.analysis.INLINE_IMAGE_LIMIT", 1), \
                patch("help_me_tidy.execution.time.sleep"):
            failure = self.http.post(path + "/analysis", json=request)
            self.assertEqual(failure.status_code, 503, failure.text)
            self.assertCountEqual(uploaded, deleted)
            wrong = self.http.post(path + "/analysis", json={**request, "user_message": "不同內容"})
            self.assertEqual(wrong.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
            success = self.http.post(path + "/analysis", json=request)
        self.assertEqual(success.status_code, 200, success.text)
        self.assertEqual(success.json()["scene"]["image_ids"], request["image_ids"])
        self.assertEqual(len(uploaded), 4)
        self.assertCountEqual(uploaded, deleted)
        self.assertTrue(all(not p.inline_data for p in parts))
        self.assertEqual(len(self.http.get(path).json()["messages"]), 1)
