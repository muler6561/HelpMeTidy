"""
backend/agent_adapter.py - 串接組員 B 已完成模組的混合轉接層
- analyze_scene: 呼叫 help_me_tidy.analysis.analyze_scene（連線 Gemini API，含 404/429/503 自動切換備援模型）
- create_plan: 呼叫 help_me_tidy.planning（parse_requirements + create_plan）
- handle_message: 暫時繼承 MockAgent，待組員 B 完成第 6-7 步後替換
"""

import io
import os
from typing import Dict, List

from dotenv import load_dotenv
from google import genai
from google.genai.errors import ClientError, ServerError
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

load_dotenv(override=True)


def _get_candidate_models(client: genai.Client, primary: str) -> List[str]:
    """組合主模型與金鑰支援的其他現役 Flash / Lite 備援模型（排除已停用的舊版）。"""
    candidates = [primary] if primary else []
    try:
        available = [
            m.name.removeprefix("models/")
            for m in client.models.list()
            if "flash" in m.name.lower()
            and not any(
                skip in m.name.lower()
                for skip in (
                    "1.0",
                    "1.5",
                    "2.0",
                    "2.5",
                    "embedding",
                    "audio",
                    "tts",
                    "image",
                    "veo",
                    "thinking",
                )
            )
        ]
        lite_models = [m for m in available if "lite" in m.lower() and m not in candidates]
        other_models = [m for m in available if "lite" not in m.lower() and m not in candidates]
        candidates.extend(lite_models + other_models)
    except Exception:
        pass
    return candidates


class HybridAgent(MockAgent):
    def analyze_scene(
        self,
        session_id: str,
        images: List[ImageRef],
        image_bytes_map: Dict[str, bytes],
        user_message: str,
    ) -> SceneAnalysis:
        load_dotenv(override=True)
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("缺少 GEMINI_API_KEY，無法呼叫照片分析模型。")

        primary_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
        client = genai.Client(api_key=api_key)

        first_img = images[0]
        pil_image = Image.open(io.BytesIO(image_bytes_map[first_img.image_id]))
        if pil_image.mode not in ("RGB", "L"):
            pil_image = pil_image.convert("RGB")
        pil_image.thumbnail((1280, 1280))

        models_to_try = _get_candidate_models(client, primary_model)
        last_err: Exception | None = None

        for model_name in models_to_try:
            try:
                print(f"[analyze_scene] 嘗試模型: {model_name}, 圖片尺寸: {pil_image.size}")
                scene_analysis, _sdk_response = real_analyze_scene(
                    client,
                    pil_image,
                    user_message,
                    model=model_name,
                    image_id=first_img.image_id,
                    allocator=allocate_id,
                )
                return scene_analysis
            except ServerError as exc:
                print(f"[analyze_scene] 模型 {model_name} 暫時滿載 (503)，切換下一個備援模型...")
                last_err = exc
                continue
            except ClientError as exc:
                code = getattr(exc, "code", None)
                if code in (404, 429):
                    print(f"[analyze_scene] 模型 {model_name} 無法使用 ({code})，切換下一個備援模型...")
                    last_err = exc
                    continue
                raise

        if last_err is not None:
            raise last_err
        raise RuntimeError("找不到可用的 Gemini Flash 模型。")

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

        draft = real_create_plan(scene, parsed_req, based_on_revision=rev)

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