"""
backend/test_schemas.py - 資料模型與契約驗證測試
驗證 help_me_tidy 核心模型匯入與 backend/schemas.py HTTP 模型規則。
"""

import unittest
from datetime import datetime, timezone

from pydantic import ValidationError

from backend.schemas import (
    AgentResult,
    AgentStatus,
    Assignment,
    Error,
    ImageRef,
    LocationRecord,
    LocationSource,
    Plan,
    PlanStep,
    Question,
    Requirement,
    Requirements,
    SceneAnalysis,
    SessionState,
)


def make_valid_plan() -> Plan:
    return Plan(
        plan_id="plan_01",
        plan_version=1,
        based_on_revision=0,
        change_reason="初次規劃",
        assignments=[
            Assignment(
                item_id="item_01",
                region_id="reg_01",
                reason="方便取用",
                fit_status="unknown",
            )
        ],
        steps=[
            PlanStep(
                step_id="step_01",
                instruction="先確認空間再將課本放上桌面",
                item_ids=["item_01"],
                target_region_id="reg_01",
                status="pending",
                completed_at=None,
            )
        ],
        pending_confirmations=["尚未確認桌面剩餘空間"],
    )


class TestSchemas(unittest.TestCase):
    def test_scene_analysis_keeps_unknown_dimensions_as_none(self) -> None:
        scene = SceneAnalysis.model_validate(
            {
                "image_ids": ["img_01"],
                "items": [
                    {
                        "item_id": "item_01",
                        "name": "課本",
                        "observed_region_id": "reg_01",
                        "observation": "桌面上的課本",
                        "needs_confirmation": False,
                    }
                ],
                "regions": [
                    {
                        "region_id": "reg_01",
                        "name": "桌面",
                        "availability": "available",
                        "dimensions": {
                            "width_cm": None,
                            "depth_cm": None,
                            "height_cm": None,
                        },
                        "needs_confirmation": False,
                    }
                ],
                "relations": [
                    {"item_id": "item_01", "region_id": "reg_01", "relation": "on"}
                ],
                "questions": [],
                "confirmed": False,
            }
        )
        self.assertFalse(scene.confirmed)
        self.assertIsNone(scene.regions[0].dimensions.width_cm)
        self.assertIsNone(scene.regions[0].dimensions.depth_cm)
        self.assertIsNone(scene.regions[0].dimensions.height_cm)

    def test_contract_forbids_unknown_extra_fields(self) -> None:
        with self.assertRaises(ValidationError):
            Assignment(
                item_id="item_01",
                region_id="reg_01",
                reason="測試",
                fit_status="unknown",
                extra_unexpected="boom",  # type: ignore[call-arg]
            )

    def test_requirement_rules_validation(self) -> None:
        # required_region 只允許單一目標區域
        with self.assertRaises(ValidationError):
            Requirement(
                requirement_id="req_01",
                kind="hard_constraint",
                rule="required_region",
                item_ids=["item_01"],
                region_ids=["reg_01", "reg_02"],
                value=None,
                source_text="課本必須放在桌面或書架",
            )

        # keep_region_empty 不可指定物品
        with self.assertRaises(ValidationError):
            Requirement(
                requirement_id="req_02",
                kind="hard_constraint",
                rule="keep_region_empty",
                item_ids=["item_01"],
                region_ids=["reg_01"],
                value=None,
                source_text="桌面要留空",
            )

        # usage_frequency 必須提供 value
        with self.assertRaises(ValidationError):
            Requirement(
                requirement_id="req_03",
                kind="usage",
                rule="usage_frequency",
                item_ids=["item_01"],
                region_ids=[],
                value=None,
                source_text="課本每天用",
            )

    def test_requirements_source_text_traceability(self) -> None:
        entry = Requirement(
            requirement_id="req_01",
            kind="usage",
            rule="usage_frequency",
            item_ids=["item_01"],
            region_ids=[],
            value="daily",
            source_text="計算機每天用",
        )
        valid = Requirements(
            source_text="計算機每天用，不要放抽屜",
            entries=[entry],
            questions=[],
        )
        self.assertEqual(valid.source_text, "計算機每天用，不要放抽屜")

        # 若提供頂層 source_text，子條件原文必須可追溯
        with self.assertRaises(ValidationError):
            Requirements(
                source_text="完全不同的句子",
                entries=[entry],
                questions=[],
            )

    def test_plan_step_completion_timestamp_rules(self) -> None:
        # completed 卻無時間
        with self.assertRaises(ValidationError):
            PlanStep(
                step_id="step_01",
                instruction="移動課本",
                item_ids=["item_01"],
                target_region_id="reg_01",
                status="completed",
                completed_at=None,
            )

        # completed 時間沒有時區
        with self.assertRaises(ValidationError):
            PlanStep(
                step_id="step_01",
                instruction="移動課本",
                item_ids=["item_01"],
                target_region_id="reg_01",
                status="completed",
                completed_at="2026-11-30T10:00:00",
            )

        # pending 卻有時間
        with self.assertRaises(ValidationError):
            PlanStep(
                step_id="step_01",
                instruction="移動課本",
                item_ids=["item_01"],
                target_region_id="reg_01",
                status="pending",
                completed_at="2026-11-30T10:00:00+00:00",
            )

        # 合法的 completed 步驟
        step = PlanStep(
            step_id="step_01",
            instruction="移動課本",
            item_ids=["item_01"],
            target_region_id="reg_01",
            status="completed",
            completed_at="2026-11-30T10:00:00+00:00",
        )
        self.assertEqual(step.status, "completed")

    def test_location_record_rules(self) -> None:
        now = datetime.now(timezone.utc)

        # user_confirmation 不可帶 step_id
        with self.assertRaises(ValidationError):
            LocationRecord(
                item_id="item_01",
                region_id="reg_01",
                confirmed_at=now,
                source=LocationSource.USER_CONFIRMATION,
                step_id="step_01",
            )

        # step_completion 必須帶 step_id
        with self.assertRaises(ValidationError):
            LocationRecord(
                item_id="item_01",
                region_id="reg_01",
                confirmed_at=now,
                source=LocationSource.STEP_COMPLETION,
                step_id=None,
            )

        rec = LocationRecord(
            item_id="item_01",
            region_id="reg_01",
            confirmed_at=now,
            source=LocationSource.USER_CONFIRMATION,
            step_id=None,
        )
        self.assertIsNone(rec.step_id)

    def test_agent_result_all_four_statuses(self) -> None:
        plan = make_valid_plan()
        q = Question(question_id="q_01", text="書架可用嗎？", related_ids=["reg_02"])
        err = Error(code="MODEL_TIMEOUT", message="逾時", retryable=True)

        # 1. needs_input（至少一題、error 為 null）
        r_input = AgentResult(
            request_id="req_1",
            session_id="ses_1",
            revision=1,
            status=AgentStatus.NEEDS_INPUT,
            message="請確認書架狀態",
            questions=[q],
        )
        self.assertEqual(r_input.status, AgentStatus.NEEDS_INPUT)

        with self.assertRaises(ValidationError):
            AgentResult(
                request_id="req_1",
                session_id="ses_1",
                revision=1,
                status=AgentStatus.NEEDS_INPUT,
                message="缺少題目",
                questions=[],
            )

        # 2. plan_ready（必須有 plan）
        r_plan = AgentResult(
            request_id="req_2",
            session_id="ses_1",
            revision=2,
            status=AgentStatus.PLAN_READY,
            message="計畫完成",
            plan=plan,
        )
        self.assertIsNotNone(r_plan.plan)

        with self.assertRaises(ValidationError):
            AgentResult(
                request_id="req_2",
                session_id="ses_1",
                revision=2,
                status=AgentStatus.PLAN_READY,
                message="缺少計畫",
                plan=None,
            )

        # 3. answered（error 必須為 null）
        r_ans = AgentResult(
            request_id="req_3",
            session_id="ses_1",
            revision=2,
            status=AgentStatus.ANSWERED,
            message="尚未有確認位置",
        )
        self.assertIsNone(r_ans.error)

        with self.assertRaises(ValidationError):
            AgentResult(
                request_id="req_3",
                session_id="ses_1",
                revision=2,
                status=AgentStatus.ANSWERED,
                message="不該帶錯誤",
                error=err,
            )

        # 4. failed（必須帶 error）
        r_fail = AgentResult(
            request_id="req_4",
            session_id="ses_1",
            revision=2,
            status=AgentStatus.FAILED,
            message="模型暫時失敗",
            error=err,
        )
        self.assertEqual(r_fail.error.code, "MODEL_TIMEOUT")

        with self.assertRaises(ValidationError):
            AgentResult(
                request_id="req_4",
                session_id="ses_1",
                revision=2,
                status=AgentStatus.FAILED,
                message="漏填錯誤物件",
                error=None,
            )

    def test_session_state_defaults(self) -> None:
        state = SessionState(session_id="session_01")
        self.assertEqual(state.revision, 0)
        self.assertIsNone(state.scene)
        self.assertIsNone(state.current_plan)
        self.assertEqual(state.images, [])
        self.assertEqual(state.requirements.entries, [])
        self.assertEqual(state.requirements.questions, [])
        self.assertEqual(state.locations, [])
        self.assertEqual(state.pending_questions, [])
        self.assertEqual(state.messages, [])
        # ImageRef 基本驗證
        ref = ImageRef(image_id="img_01", mime_type="image/jpeg", size_bytes=1024)
        self.assertEqual(ref.size_bytes, 1024)


if __name__ == "__main__":
    unittest.main()