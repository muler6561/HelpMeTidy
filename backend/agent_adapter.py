"""
backend/agent_adapter.py - 串接組員 B 已完成模組的混合轉接層
- analyze_scene: 呼叫 help_me_tidy.analysis.analyze_scene（連線 Gemini API）
- create_plan: 呼叫 help_me_tidy.planning（parse_requirements + create_plan）
- handle_message: 暫時繼承 MockAgent，待組員 B 完成第 6-7 步後替換
"""

import io
import os
from typing import Dict, List

from dotenv import load_dotenv
from google import genai
from PIL import Image

from help_me_tidy.analysis import analyze_scene as real_analyze_scene
from help_me_tidy.planning import (
    create_plan as real_create_plan,
    parse_requirements,
)
from help_me_tidy.scene import Question, SceneAnalysis, allocate_id
from help_me_tidy.tools import Plan, ToolContext, Tools

from backend.main import MockAgent, _raise_from_tool_result
from backend.schemas import AgentResult, AgentStatus, Error, ImageRef

load_dotenv()


class HybridAgent(MockAgent):
    def analyze_scene(
        self,
        session_id: str,
        images: List[ImageRef],
        image_bytes_map: Dict[str, bytes],
        user_message: str,
    ) -> SceneAnalysis:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("缺少 GEMINI_API_KEY，無法呼叫照片分析模型。")

        model_name = os.getenv("GEMINI_MODEL", "gemini-3.6-flash").strip()
        client = genai.Client(api_key=api_key)

        # 組員 B 目前的 analyze_scene 為單張照片接口，先取第一張送入分析
        first_img = images[0]
        pil_image = Image.open(io.BytesIO(image_bytes_map[first_img.image_id]))

        scene_analysis, _sdk_response = real_analyze_scene(
            client,
            pil_image,
            user_message,
            model=model_name,
            image_id=first_img.image_id,
            allocator=allocate_id,
        )
        return scene_analysis

    def create_plan(
        self,
        tools_client: Tools,
        session_id: str,
        request_id: str,
        expected_revision: int,
        user_message: str,
    ) -> AgentResult:
        state_res = tools_client.get_session_state(ToolContext(session_id=session_id))
        if not state_res["ok"]:
            _raise_from_tool_result(state_res, request_id)
        state = state_res["data"]
        rev = state_res["revision"]
        scene = SceneAnalysis.model_validate(state["scene"])

        # 1. 呼叫組員 B 的需求解析器，並透過 update_requirements 寫入狀態
        parsed_req = parse_requirements(scene, user_message)
        upd_res = tools_client.update_requirements(
            ToolContext(
                session_id=session_id,
                operation_id=f"{request_id}:update_req",
                expected_revision=rev,
            ),
            parsed_req.model_dump(mode="json"),
        )
        if not upd_res["ok"]:
            _raise_from_tool_result(upd_res, request_id)
        rev = upd_res["revision"]

        # 2. 呼叫組員 B 的第一版規劃器（無副作用草稿）
        draft = real_create_plan(scene, parsed_req, based_on_revision=rev)

        # 資訊不足、有未確認項或句型無法解析 -> 回 needs_input
        if draft.status == "needs_input" or draft.plan is None:
            questions = [
                Question.model_validate(
                    q.model_dump(mode="json") if hasattr(q, "model_dump") else q
                )
                for q in getattr(draft, "questions", [])
            ]
            if not questions:
                questions = [
                    Question(
                        question_id=allocate_id("q"),
                        text="請補充目前各收納區域的可用空間或整理限制。",
                        related_ids=[],
                    )
                ]
            msg = (
                getattr(draft, "message", None)
                or "部分條件或空間資訊尚待確認，請先補充後再產生計畫。"
            )
            return AgentResult(
                request_id=request_id,
                session_id=session_id,
                revision=rev,
                status=AgentStatus.NEEDS_INPUT,
                message=msg,
                questions=questions,
                plan=None,
                location=None,
                error=None,
            )

        # 3. 將 planning.Plan 轉為 dict，送交 tools.validate_plan 與 save_plan 正式寫入
        candidate = draft.plan.model_dump(mode="json")
        val_res = tools_client.validate_plan(ToolContext(session_id=session_id), candidate)
        if not val_res["ok"] or not val_res["data"]["valid"]:
            return AgentResult(
                request_id=request_id,
                session_id=session_id,
                revision=rev,
                status=AgentStatus.FAILED,
                message="規劃結果未通過規則檢查，已保留既有狀態。",
                error=Error(
                    code="PLAN_INVALID",
                    message="候選計畫未通過驗證。",
                    retryable=False,
                    details={
                        "violations": val_res.get("data", {}).get("violations", [])
                    },
                ),
            )

        save_res = tools_client.save_plan(
            ToolContext(
                session_id=session_id,
                operation_id=f"{request_id}:save_plan",
                expected_revision=rev,
            ),
            candidate,
        )
        if not save_res["ok"]:
            _raise_from_tool_result(save_res, request_id)

        saved_plan = Plan.model_validate(save_res["data"]["plan"])
        return AgentResult(
            request_id=request_id,
            session_id=session_id,
            revision=save_res["revision"],
            status=AgentStatus.PLAN_READY,
            message="已根據照片辨識與您的需求建立第一版收納計畫。",
            questions=[],
            plan=saved_plan,
            location=None,
            error=None,
        )