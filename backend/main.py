"""
backend/main.py - Help Me Tidy FastAPI HTTP 整合層
實作 FRONTEND_API.md 定義的 /api/v1 路由，底層串接：
- backend.storage.SQLiteBackend（正式 SQLite 儲存與 ToolBackend Adapter）
- help_me_tidy.tools.Tools / UserActions（組員 B 的工具與驗證契約）
- Gemini Agent 模組用於照片分析、初次規劃與對話
"""

import logging
from typing import Any, Dict, List, Optional, Protocol

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from help_me_tidy.dialogue import reported_removed_item
from help_me_tidy.scene import Item, Question, SceneAnalysis, allocate_id
from help_me_tidy.execution import RunStopped
from help_me_tidy.tools import Plan, Requirements, ToolContext, Tools, UserActions

from backend.schemas import (
    AgentResult,
    AgentStatus,
    AnalyzeSceneRequest,
    CompleteStepRequest,
    CompleteStepResponse,
    ConfirmLocationRequest,
    ConfirmLocationResponse,
    ConfirmSceneRequest,
    CreatePlanRequest,
    CreateSessionRequest,
    CreateSessionResponse,
    Error,
    HttpErrorResponse,
    ImageRef,
    ItemLocationResponse,
    LocationRecord,
    MessageRole,
    RenameItemRequest,
    AddItemRequest,
    AddItemResponse,
    DeleteItemRequest,
    DeleteItemResponse,
    RenameItemResponse,
    SaveLayoutRequest,
    SaveLayoutResponse,
    SceneResponse,
    SendMessageRequest,
    SessionState,
    UploadImagesResponse,
)
from backend.storage import SQLiteBackend

logger = logging.getLogger("help_me_tidy.backend")
if not logger.handlers:
    logger.addHandler(logging.StreamHandler())
logger.setLevel(logging.INFO)
logger.propagate = False


# ==============================================================================
# 1. HTTP 錯誤碼映射與例外處理（FRONTEND_API.md 第 5 節）
# ==============================================================================

ERROR_STATUS_MAP: Dict[str, int] = {
    "INVALID_REQUEST": 400,
    "UNKNOWN_TOOL": 400,
    "SESSION_NOT_FOUND": 404,
    "ITEM_NOT_FOUND": 404,
    "REVISION_CONFLICT": 409,
    "PLAN_VERSION_CONFLICT": 409,
    "SCENE_NOT_CONFIRMED": 409,
    "PLAN_ALREADY_EXISTS": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "REQUEST_IN_PROGRESS": 409,
    "IMAGE_TOO_LARGE": 413,
    "UNSUPPORTED_IMAGE_TYPE": 415,
    "INVALID_SCENE": 422,
    "INVALID_REFERENCE": 422,
    "PLAN_INVALID": 422,
    "RATE_LIMITED": 429,
    "SERVICE_UNAVAILABLE": 503,
}


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        request_id: str = "",
        retryable: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.status_code = status_code
        self.request_id = request_id
        self.error = Error(
            code=code,
            message=message,
            retryable=retryable,
            details=details or {},
        )


def _raise_from_tool_result(result: dict, request_id: str = "") -> None:
    """將 ToolBackend / Tools 回傳的失敗 envelope 轉為對應的 HTTP ApiError。"""
    err = result.get("error") or {}
    code = err.get("code", "INVALID_REQUEST")
    status_code = ERROR_STATUS_MAP.get(code, 400)
    details = dict(err.get("details") or {})
    if code == "REVISION_CONFLICT" and result.get("revision") is not None:
        details.setdefault("current_revision", result["revision"])
    raise ApiError(
        status_code=status_code,
        code=code,
        message=err.get("message", "請求處理失敗。"),
        request_id=request_id,
        retryable=bool(err.get("retryable", False)),
        details=details,
    )


# ==============================================================================
# 2. Agent 模組協議與 MockAgent（供前端串接與首次展示驗證）
# ==============================================================================


class AgentModuleProtocol(Protocol):
    def analyze_scene(
        self,
        session_id: str,
        images: List[ImageRef],
        image_bytes_map: Dict[str, bytes],
        user_message: str,
        *,
        request_id: str | None = None,
    ) -> SceneAnalysis: ...

    def create_plan(
        self,
        tools_client: Tools,
        session_id: str,
        request_id: str,
        expected_revision: int,
        user_message: str,
    ) -> AgentResult: ...

    def handle_message(
        self,
        tools_client: Tools,
        session_id: str,
        request_id: str,
        expected_revision: int,
        user_message: str,
    ) -> AgentResult: ...


class MockAgent:
    """
    符合 help_me_tidy.tools.validate 契約的離線模擬 Agent，支援首次展示完整劇本：
    1. 分析照片 -> 辨識「課本」「文具盒」與「桌面」「第一層抽屜」「書架中層」
    2. 建立第一版計畫 -> 課本放第一層抽屜、文具盒放桌面（fit_status 一律 unknown）
    3. 回報「抽屜放不下」-> 更新需求並產出 v2 計畫（改放書架中層，保留已完成步驟）
    4. 詢問位置 -> 呼叫 lookup_item_location，區分已確認位置與僅建議位置
    """

    def analyze_scene(
        self,
        session_id: str,
        images: List[ImageRef],
        image_bytes_map: Dict[str, bytes],
        user_message: str,
        *,
        request_id: str | None = None,
    ) -> SceneAnalysis:
        reg_desk = allocate_id("region")
        reg_drawer = allocate_id("region")
        reg_shelf = allocate_id("region")
        item_book = allocate_id("item")
        item_pen = allocate_id("item")
        q_shelf = allocate_id("q")

        return SceneAnalysis.model_validate(
            {
                "image_ids": [img.image_id for img in images],
                "items": [
                    {
                        "item_id": item_book,
                        "name": "課本",
                        "observed_region_id": reg_desk,
                        "observation": "散放在桌面上的課本",
                        "needs_confirmation": False,
                    },
                    {
                        "item_id": item_pen,
                        "name": "文具盒",
                        "observed_region_id": reg_desk,
                        "observation": "桌面上的常用文具盒",
                        "needs_confirmation": False,
                    },
                ],
                "regions": [
                    {
                        "region_id": reg_desk,
                        "name": "桌面",
                        "availability": "available",
                        "dimensions": {
                            "width_cm": None,
                            "depth_cm": None,
                            "height_cm": None,
                        },
                        "needs_confirmation": False,
                    },
                    {
                        "region_id": reg_drawer,
                        "name": "第一層抽屜",
                        "availability": "available",
                        "dimensions": {
                            "width_cm": None,
                            "depth_cm": None,
                            "height_cm": None,
                        },
                        "needs_confirmation": False,
                    },
                    {
                        "region_id": reg_shelf,
                        "name": "書架中層",
                        "availability": "unknown",
                        "dimensions": {
                            "width_cm": None,
                            "depth_cm": None,
                            "height_cm": None,
                        },
                        "needs_confirmation": True,
                    },
                ],
                "relations": [
                    {"item_id": item_book, "region_id": reg_desk, "relation": "on"},
                    {"item_id": item_pen, "region_id": reg_desk, "relation": "on"},
                ],
                "questions": [
                    {
                        "question_id": q_shelf,
                        "text": "書架中層目前可以使用嗎？",
                        "related_ids": [reg_shelf],
                    }
                ],
                "confirmed": False,
            }
        )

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
        scene = state["scene"]

        items = scene["items"]
        regions = scene["regions"]
        reg_desk = next((r for r in regions if "桌面" in r["name"]), regions[0])
        reg_drawer = next(
            (r for r in regions if "抽屜" in r["name"]),
            regions[1] if len(regions) > 1 else regions[0],
        )

        # 若有輸入文字，先記錄一筆可追溯的需求偏好
        cleaned_msg = user_message.strip()
        if cleaned_msg:
            req_payload = {
                "source_text": cleaned_msg,
                "entries": [
                    {
                        "requirement_id": allocate_id("req"),
                        "kind": "preference",
                        "rule": "note",
                        "item_ids": [],
                        "region_ids": [],
                        "value": cleaned_msg,
                        "source_text": cleaned_msg,
                    }
                ],
                "questions": [],
            }
            upd_res = tools_client.update_requirements(
                ToolContext(
                    session_id=session_id,
                    operation_id=f"{request_id}:update_req",
                    expected_revision=rev,
                ),
                req_payload,
            )
            if not upd_res["ok"]:
                _raise_from_tool_result(upd_res, request_id)
            rev = upd_res["revision"]

        plan_id = allocate_id("plan")
        assignments: List[dict] = []
        steps: List[dict] = []

        for idx, item in enumerate(items):
            target = reg_drawer if idx == 0 else reg_desk
            assignments.append(
                {
                    "item_id": item["item_id"],
                    "region_id": target["region_id"],
                    "reason": f"初步安排將{item['name']}收納於{target['name']}",
                    "fit_status": "unknown",
                }
            )
            steps.append(
                {
                    "step_id": allocate_id("step"),
                    "instruction": f"先確認空間後，將{item['name']}移到{target['name']}",
                    "item_ids": [item["item_id"]],
                    "target_region_id": target["region_id"],
                    "status": "pending",
                    "completed_at": None,
                }
            )

        candidate = {
            "plan_id": plan_id,
            "plan_version": 1,
            "based_on_revision": rev,
            "change_reason": "初次規劃",
            "assignments": assignments,
            "steps": steps,
            "pending_confirmations": ["尚未確認各收納區域的實際剩餘容量。"],
        }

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
                    details={"violations": val_res.get("data", {}).get("violations", [])},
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
            message="已為您建立第一版收納計畫，請先確認空間容量再依步驟整理。",
            questions=[],
            plan=saved_plan,
            location=None,
            error=None,
        )

    def handle_message(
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
        scene = state.get("scene")

        # 場景尚未確認：不得規劃，引導使用者先完成場景確認
        if not scene or not scene.get("confirmed"):
            return AgentResult(
                request_id=request_id,
                session_id=session_id,
                revision=rev,
                status=AgentStatus.NEEDS_INPUT,
                message="請先完成照片辨識結果確認，再開始建立或調整收納計畫。",
                questions=[
                    Question(
                        question_id=allocate_id("q"),
                        text="您是否已確認照片中的物品與區域？",
                        related_ids=[],
                    )
                ],
                plan=None,
                location=None,
                error=None,
            )

        items = scene["items"]
        regions = scene["regions"]
        region_names = {r["region_id"]: r["name"] for r in regions}

        # 情境 A：詢問物品位置（一定透過 lookup_item_location 查詢）
        if any(kw in user_message for kw in ("在哪", "位置", "放在哪")):
            target_item = next(
                (i for i in items if i["name"] in user_message), items[0]
            )
            loc_res = tools_client.lookup_item_location(
                ToolContext(session_id=session_id), target_item["item_id"]
            )
            if not loc_res["ok"]:
                _raise_from_tool_result(loc_res, request_id)
            loc_data = loc_res["data"]
            confirmed_loc = loc_data.get("location")
            suggested_rid = loc_data.get("suggested_region_id")

            if confirmed_loc is not None:
                reg_name = region_names.get(
                    confirmed_loc["region_id"], confirmed_loc["region_id"]
                )
                reply = f"{target_item['name']}最後確認放在{reg_name}。"
                loc_obj = LocationRecord.model_validate(confirmed_loc)
            elif suggested_rid is not None:
                reg_name = region_names.get(suggested_rid, suggested_rid)
                reply = f"{target_item['name']}目前沒有已確認的位置紀錄；計畫僅建議放在{reg_name}，尚未確認移動。"
                loc_obj = None
            else:
                reply = f"{target_item['name']}目前沒有任何已確認的位置紀錄。"
                loc_obj = None

            return AgentResult(
                request_id=request_id,
                session_id=session_id,
                revision=loc_res["revision"],
                status=AgentStatus.ANSWERED,
                message=reply,
                questions=[],
                plan=None,
                location=loc_obj,
                error=None,
            )

        # 情境 B：尚未有計畫 -> 直接建立第一版計畫
        current_plan = state.get("current_plan")
        if current_plan is None:
            return self.create_plan(
                tools_client, session_id, request_id, rev, user_message
            )

        # 情境 C：回報「放不下」-> 新增 forbidden_region 限制並重規劃受影響物品，保留已完成步驟
        if "放不下" in user_message:
            reg_drawer = next((r for r in regions if "抽屜" in r["name"]), None)
            reg_shelf = next((r for r in regions if "書架" in r["name"]), regions[-1])
            if reg_drawer is None:
                return AgentResult(
                    request_id=request_id,
                    session_id=session_id,
                    revision=rev,
                    status=AgentStatus.NEEDS_INPUT,
                    message="請問您指的是哪一個收納區域放不下？",
                    questions=[
                        Question(
                            question_id=allocate_id("q"),
                            text="請告訴我放不下的區域名稱與可改放的替代區域。",
                            related_ids=[r["region_id"] for r in regions],
                        )
                    ],
                )

            affected_item_ids = [
                a["item_id"]
                for a in current_plan["assignments"]
                if a["region_id"] == reg_drawer["region_id"]
            ]
            if not affected_item_ids:
                affected_item_ids = [items[0]["item_id"]]

            # 1. 更新需求：為受影響物品加上對抽屜的 forbidden_region 硬限制
            existing_reqs = state.get("requirements") or {"entries": [], "questions": []}
            new_entries = list(existing_reqs.get("entries", []))
            new_entries.append(
                {
                    "requirement_id": allocate_id("req"),
                    "kind": "hard_constraint",
                    "rule": "forbidden_region",
                    "item_ids": affected_item_ids,
                    "region_ids": [reg_drawer["region_id"]],
                    "value": None,
                    "source_text": user_message.strip(),
                }
            )
            upd_req = tools_client.update_requirements(
                ToolContext(
                    session_id=session_id,
                    operation_id=f"{request_id}:update_req",
                    expected_revision=rev,
                ),
                {
                    "source_text": None,
                    "entries": new_entries,
                    "questions": [],
                },
            )
            if not upd_req["ok"]:
                _raise_from_tool_result(upd_req, request_id)
            rev = upd_req["revision"]

            # 2. 產生下一版計畫：只修改受影響配置並配發新 step_id，保留未受影響的已完成步驟
            item_names = {i["item_id"]: i["name"] for i in items}
            new_assignments: List[dict] = []
            for a in current_plan["assignments"]:
                if a["item_id"] in affected_item_ids:
                    new_assignments.append(
                        {
                            "item_id": a["item_id"],
                            "region_id": reg_shelf["region_id"],
                            "reason": f"因{reg_drawer['name']}放不下，改安排至{reg_shelf['name']}",
                            "fit_status": "unknown",
                        }
                    )
                else:
                    new_assignments.append(dict(a))

            new_steps: List[dict] = []
            for s in current_plan["steps"]:
                if any(iid in affected_item_ids for iid in s["item_ids"]):
                    names = "、".join(item_names.get(i, i) for i in s["item_ids"])
                    new_steps.append(
                        {
                            "step_id": allocate_id("step"),
                            "instruction": f"先確認空間後，將{names}改移到{reg_shelf['name']}",
                            "item_ids": list(s["item_ids"]),
                            "target_region_id": reg_shelf["region_id"],
                            "status": "pending",
                            "completed_at": None,
                        }
                    )
                else:
                    # 未受影響步驟：完整保留原 step_id、status 與 completed_at
                    new_steps.append(dict(s))

            v2_candidate = {
                "plan_id": current_plan["plan_id"],
                "plan_version": current_plan["plan_version"] + 1,
                "based_on_revision": rev,
                "change_reason": f"使用者回報：{user_message.strip()}",
                "assignments": new_assignments,
                "steps": new_steps,
                "pending_confirmations": [f"尚未確認{reg_shelf['name']}的實際剩餘容量。"],
            }

            val_res = tools_client.validate_plan(
                ToolContext(session_id=session_id), v2_candidate
            )
            if not val_res["ok"] or not val_res["data"]["valid"]:
                return AgentResult(
                    request_id=request_id,
                    session_id=session_id,
                    revision=rev,
                    status=AgentStatus.FAILED,
                    message="修正後的計畫未通過規則檢查，已保留原本進度。",
                    error=Error(
                        code="PLAN_INVALID",
                        message="修正計畫驗證失敗。",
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
                v2_candidate,
            )
            if not save_res["ok"]:
                _raise_from_tool_result(save_res, request_id)

            return AgentResult(
                request_id=request_id,
                session_id=session_id,
                revision=save_res["revision"],
                status=AgentStatus.PLAN_READY,
                message=f"已更新為第 {v2_candidate['plan_version']} 版計畫，將受影響物品改放至{reg_shelf['name']}，並保留您已完成的進度。",
                questions=[],
                plan=Plan.model_validate(save_res["data"]["plan"]),
                location=None,
                error=None,
            )

        # 情境 D：一般對話回覆
        return AgentResult(
            request_id=request_id,
            session_id=session_id,
            revision=rev,
            status=AgentStatus.ANSWERED,
            message=f"已收到您的訊息：「{user_message}」。如需調整收納配置或查詢物品位置，請直接告訴我。",
            questions=[],
            plan=None,
            location=None,
            error=None,
        )


# ==============================================================================
# 3. FastAPI 應用程式與全域執行實例
# ==============================================================================

app = FastAPI(title="Help Me Tidy Backend API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from backend.agent_adapter import HybridAgent

backend = SQLiteBackend()
tools = Tools(backend)
user_actions = UserActions(backend)
agent: AgentModuleProtocol = HybridAgent()

def configure_runtime(
    new_backend: SQLiteBackend, new_agent: Optional[AgentModuleProtocol] = None
) -> None:
    """供測試或組員 B 替換正式 Agent 時統一重置底層依賴。"""
    global backend, tools, user_actions, agent
    backend = new_backend
    tools = Tools(backend)
    user_actions = UserActions(backend)
    if new_agent is not None:
        agent = new_agent


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    body = HttpErrorResponse(request_id=exc.request_id, error=exc.error)
    return JSONResponse(
        status_code=exc.status_code, content=body.model_dump(mode="json")
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    req_id = ""
    try:
        raw = await request.json()
        if isinstance(raw, dict) and isinstance(raw.get("request_id"), str):
            req_id = raw["request_id"]
    except Exception:
        pass

    safe_errors = jsonable_encoder(exc.errors())
    first_msg = safe_errors[0].get("msg", "") if safe_errors else ""
    detail_msg = f"：{first_msg}" if first_msg else "。"

    body = HttpErrorResponse(
        request_id=req_id,
        error=Error(
            code="INVALID_REQUEST",
            message=f"請求欄位缺少或格式錯誤{detail_msg}",
            retryable=False,
            details={"errors": safe_errors},
        ),
    )
    return JSONResponse(status_code=400, content=body.model_dump(mode="json"))


# ==============================================================================
# 4. 10 條前端 HTTP API 路由（FRONTEND_API.md 第 3 節）
# ==============================================================================


@app.post(
    "/api/v1/sessions",
    status_code=201,
    response_model=CreateSessionResponse,
)
def create_session(req: CreateSessionRequest) -> CreateSessionResponse:
    res = backend.create_session(request_id=req.request_id)
    if not res["ok"]:
        _raise_from_tool_result(res, req.request_id)
    return CreateSessionResponse(
        request_id=req.request_id,
        session_id=res["data"]["session_id"],
        revision=res["revision"],
    )


@app.post(
    "/api/v1/sessions/{sid}/images",
    status_code=201,
    response_model=UploadImagesResponse,
)
async def upload_images(
    sid: str,
    request_id: str = Form(...),
    expected_revision: int = Form(..., ge=0),
    files: List[UploadFile] = File(...),
) -> UploadImagesResponse:
    file_payloads: List[Dict[str, Any]] = []
    for f in files:
        content = await f.read()
        file_payloads.append({"mime_type": f.content_type or "", "content": content})

    ctx = ToolContext(
        session_id=sid,
        operation_id=f"req:{request_id}",
        expected_revision=expected_revision,
    )
    res = backend.store_images(ctx, file_payloads)
    if not res["ok"]:
        _raise_from_tool_result(res, request_id)
    return UploadImagesResponse(
        request_id=request_id,
        session_id=sid,
        revision=res["revision"],
        images=[ImageRef.model_validate(img) for img in res["data"]],
    )


@app.get(
    "/api/v1/sessions/{sid}/images/{image_id}",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}, "image/png": {}}},
        404: {"model": HttpErrorResponse},
    },
)
def download_image(sid: str, image_id: str) -> Response:
    image = backend.get_image(sid, image_id)
    if image is None:
        raise ApiError(404, "IMAGE_NOT_FOUND", "這個工作階段沒有這張照片，或原始檔案已遺失。")
    mime_type, content = image
    return Response(content, media_type=mime_type, headers={"Cache-Control": "no-store"})


@app.post(
    "/api/v1/sessions/{sid}/analysis",
    status_code=200,
    response_model=SceneResponse,
)
def analyze_scene(sid: str, req: AnalyzeSceneRequest) -> Any:
    payload = {
        "route": "analysis",
        "session_id": sid,
        "expected_revision": req.expected_revision,
        "image_ids": req.image_ids,
        "user_message": req.user_message,
    }
    cached, payload_hash = backend.begin_http_request(req.request_id, payload)
    if cached is not None:
        return JSONResponse(status_code=cached[0], content=cached[1])

    try:
        state_res = tools.get_session_state(ToolContext(session_id=sid))
        if not state_res["ok"]:
            _raise_from_tool_result(state_res, req.request_id)
        state = state_res["data"]
        rev = state_res["revision"]

        resumed = rev == req.expected_revision + 1 and any(
            m.get("request_id") == req.request_id and m.get("role") == "user"
            and m.get("text") == req.user_message for m in state["messages"]
        )
        if rev != req.expected_revision and not resumed:
            raise ApiError(
                409,
                "REVISION_CONFLICT",
                "資料已有更新，請重新載入。",
                request_id=req.request_id,
                details={"current_revision": rev},
            )
        if state.get("current_plan") is not None:
            raise ApiError(
                409,
                "PLAN_ALREADY_EXISTS",
                "已建立計畫，不可再重新執行初始照片分析。",
                request_id=req.request_id,
            )

        if len(set(req.image_ids)) != len(req.image_ids):
            raise ApiError(422, "INVALID_REFERENCE", "分析使用的圖片 ID 不可重複。", request_id=req.request_id)
        # 驗證所有 image_ids 皆屬於本 session
        img_map = {img["image_id"]: ImageRef.model_validate(img) for img in state["images"]}
        selected_refs: List[ImageRef] = []
        image_bytes_map: Dict[str, bytes] = {}
        for img_id in req.image_ids:
            if img_id not in img_map:
                raise ApiError(
                    422,
                    "INVALID_REFERENCE",
                    f"圖片 ID '{img_id}' 不屬於此工作階段。",
                    request_id=req.request_id,
                )
            raw = backend.get_image_bytes(sid, img_id)
            if raw is None:
                raise ApiError(
                    503,
                    "SERVICE_UNAVAILABLE",
                    f"無法讀取圖片 '{img_id}' 的檔案內容。",
                    request_id=req.request_id,
                    retryable=True,
                )
            selected_refs.append(img_map[img_id])
            image_bytes_map[img_id] = raw

        # 先保存使用者輸入文字
        if not resumed:
            msg_res = backend.append_message(
                ToolContext(session_id=sid, operation_id=f"{req.request_id}:user_msg", expected_revision=rev),
                MessageRole.USER, req.user_message, req.request_id,
            )
            if not msg_res["ok"]:
                _raise_from_tool_result(msg_res, req.request_id)
            rev = msg_res["revision"]

        # 呼叫 Agent 分析照片（分析接口模型失敗依規格回 HTTP 503）
        try:
            analyzed_scene = agent.analyze_scene(
                sid, selected_refs, image_bytes_map, req.user_message, request_id=req.request_id
            )
        except RunStopped as exc:
            raise ApiError(
                503, "SERVICE_UNAVAILABLE" if exc.retryable else exc.code, str(exc),
                request_id=req.request_id, retryable=exc.retryable, details=exc.details,
            ) from None
        except Exception:
            logger.exception("analyze_scene_unexpected_error request_id=%r session_id=%r", req.request_id, sid)
            raise ApiError(
                503,
                "SERVICE_UNAVAILABLE",
                "照片分析服務暫時無法回應，請稍後重試。",
                request_id=req.request_id,
                retryable=True,
            )

        save_res = backend.save_scene(
            ToolContext(
                session_id=sid,
                operation_id=f"{req.request_id}:save_scene",
                expected_revision=rev,
            ),
            analyzed_scene,
        )
        if not save_res["ok"]:
            _raise_from_tool_result(save_res, req.request_id)

        response = SceneResponse(
            request_id=req.request_id,
            session_id=sid,
            revision=save_res["revision"],
            scene=SceneAnalysis.model_validate(save_res["data"]),
        )
        backend.finish_http_request(
            req.request_id, payload_hash, 200, response.model_dump(mode="json")
        )
        return response
    except ApiError as exc:
        backend.abort_http_request(req.request_id, retain_for_retry=exc.error.retryable)
        raise
    except Exception:
        backend.abort_http_request(req.request_id)
        raise


@app.put(
    "/api/v1/sessions/{sid}/scene/confirmation",
    status_code=200,
    response_model=SceneResponse,
)
def confirm_scene(sid: str, req: ConfirmSceneRequest) -> SceneResponse:
    ctx = ToolContext(
        session_id=sid,
        operation_id=f"req:{req.request_id}",
        expected_revision=req.expected_revision,
    )
    res = backend.confirm_scene(ctx, req.scene)
    if not res["ok"]:
        _raise_from_tool_result(res, req.request_id)
    return SceneResponse(
        request_id=req.request_id,
        session_id=sid,
        revision=res["revision"],
        scene=SceneAnalysis.model_validate(res["data"]),
    )


@app.patch('/api/v1/sessions/{sid}/plans/layout', response_model=SaveLayoutResponse)
def save_layout(sid: str, req: SaveLayoutRequest) -> SaveLayoutResponse:
    context = ToolContext(session_id=sid, operation_id=f'req:{req.request_id}',
                          expected_revision=req.expected_revision)
    result = tools.save_layout(context, req.plan_version, req.region_id, req.placements)
    if not result['ok']:
        _raise_from_tool_result(result, req.request_id)
    return SaveLayoutResponse(request_id=req.request_id, session_id=sid,
                              revision=result['revision'], plan=result['data']['plan'])


@app.patch(
    "/api/v1/sessions/{sid}/items/{item_id}",
    status_code=200,
    response_model=RenameItemResponse,
)
def rename_item(
    sid: str, item_id: str, req: RenameItemRequest
) -> RenameItemResponse:
    ctx = ToolContext(
        session_id=sid,
        operation_id=f"req:{req.request_id}",
        expected_revision=req.expected_revision,
    )
    res = backend.rename_item(ctx, item_id, req.name)
    if not res["ok"]:
        _raise_from_tool_result(res, req.request_id)
    return RenameItemResponse(
        request_id=req.request_id,
        session_id=sid,
        revision=res["revision"],
        item=Item.model_validate(res["data"]),
    )


@app.post(
    "/api/v1/sessions/{sid}/items",
    status_code=201,
    response_model=AddItemResponse,
)
def add_item(sid: str, req: AddItemRequest) -> AddItemResponse:
    ctx = ToolContext(
        session_id=sid,
        operation_id=f"req:{req.request_id}",
        expected_revision=req.expected_revision,
    )
    res = backend.add_item(ctx, req.name, req.region_id)
    if not res["ok"]:
        _raise_from_tool_result(res, req.request_id)
    loc = res["data"].get("location")
    return AddItemResponse(
        request_id=req.request_id,
        session_id=sid,
        revision=res["revision"],
        item=Item.model_validate(res["data"]["item"]),
        location=LocationRecord.model_validate(loc) if loc is not None else None,
    )


@app.delete(
    "/api/v1/sessions/{sid}/items/{item_id}",
    status_code=200,
    response_model=DeleteItemResponse,
)
@app.post(
    "/api/v1/sessions/{sid}/items/{item_id}/delete",
    status_code=200,
    response_model=DeleteItemResponse,
)
def delete_item(
    sid: str, item_id: str, req: DeleteItemRequest
) -> DeleteItemResponse:
    ctx = ToolContext(
        session_id=sid,
        operation_id=f"req:{req.request_id}",
        expected_revision=req.expected_revision,
    )
    res = backend.remove_item(ctx, item_id)
    if not res["ok"]:
        _raise_from_tool_result(res, req.request_id)
    return DeleteItemResponse(
        request_id=req.request_id,
        session_id=sid,
        revision=res["revision"],
        deleted_item_id=res["data"]["deleted_item_id"],
    )


@app.post(
    "/api/v1/sessions/{sid}/plans",
    status_code=200,
    response_model=AgentResult,
)
def create_plan(sid: str, req: CreatePlanRequest) -> Any:
    payload = {
        "route": "plans",
        "session_id": sid,
        "expected_revision": req.expected_revision,
        "user_message": req.user_message,
    }
    cached, payload_hash = backend.begin_http_request(req.request_id, payload)
    if cached is not None:
        return JSONResponse(status_code=cached[0], content=cached[1])

    try:
        state_res = tools.get_session_state(ToolContext(session_id=sid))
        if not state_res["ok"]:
            _raise_from_tool_result(state_res, req.request_id)
        state = state_res["data"]
        rev = state_res["revision"]

        if rev != req.expected_revision:
            raise ApiError(
                409,
                "REVISION_CONFLICT",
                "資料已有更新，請重新載入。",
                request_id=req.request_id,
                details={"current_revision": rev},
            )
        if not state.get("scene") or not state["scene"].get("confirmed"):
            raise ApiError(
                409,
                "SCENE_NOT_CONFIRMED",
                "場景尚未確認，請先完成辨識確認再建立計畫。",
                request_id=req.request_id,
            )
        if state.get("current_plan") is not None:
            raise ApiError(
                409,
                "PLAN_ALREADY_EXISTS",
                "第一版計畫已存在，後續修改請改用 /messages 接口。",
                request_id=req.request_id,
            )

        # 保存使用者輸入文字
        msg_res = backend.append_message(
            ToolContext(
                session_id=sid,
                operation_id=f"{req.request_id}:user_msg",
                expected_revision=rev,
            ),
            MessageRole.USER,
            req.user_message,
            req.request_id,
        )
        if not msg_res["ok"]:
            _raise_from_tool_result(msg_res, req.request_id)
        rev = msg_res["revision"]

        # 進入 Agent 執行：可預期失敗依規格回 HTTP 200 + status=failed
        try:
            result = agent.create_plan(tools, sid, req.request_id, rev, req.user_message)
        except Exception:
            logger.exception("create_plan_unexpected_error request_id=%r session_id=%r", req.request_id, sid)
            latest_rev = tools.get_session_state(ToolContext(session_id=sid))["revision"]
            result = AgentResult(
                request_id=req.request_id,
                session_id=sid,
                revision=latest_rev,
                status=AgentStatus.FAILED,
                message="規劃服務暫時無法回應，已保留先前進度。",
                questions=[],
                plan=None,
                location=None,
                error=Error(
                    code="MODEL_UNAVAILABLE",
                    message="規劃模型暫時無法使用，請稍後重試。",
                    retryable=True,
                    details={},
                ),
            )

        final_result = _persist_agent_turn(sid, req.request_id, result)
        backend.finish_http_request(
            req.request_id, payload_hash, 200, final_result.model_dump(mode="json")
        )
        return final_result
    except Exception:
        backend.abort_http_request(req.request_id)
        raise


@app.post(
    "/api/v1/sessions/{sid}/messages",
    status_code=200,
    response_model=AgentResult,
)
def send_message(sid: str, req: SendMessageRequest) -> Any:
    payload = {
        "route": "messages",
        "session_id": sid,
        "expected_revision": req.expected_revision,
        "user_message": req.user_message,
    }
    cached, payload_hash = backend.begin_http_request(req.request_id, payload)
    if cached is not None:
        return JSONResponse(status_code=cached[0], content=cached[1])

    try:
        state_res = tools.get_session_state(ToolContext(session_id=sid))
        if not state_res["ok"]:
            _raise_from_tool_result(state_res, req.request_id)
        rev = state_res["revision"]

        if rev != req.expected_revision:
            raise ApiError(
                409,
                "REVISION_CONFLICT",
                "資料已有更新，請重新載入。",
                request_id=req.request_id,
                details={"current_revision": rev},
            )

        # 保存使用者訊息
        msg_res = backend.append_message(
            ToolContext(
                session_id=sid,
                operation_id=f"{req.request_id}:user_msg",
                expected_revision=rev,
            ),
            MessageRole.USER,
            req.user_message,
            req.request_id,
        )
        if not msg_res["ok"]:
            _raise_from_tool_result(msg_res, req.request_id)
        rev = msg_res["revision"]

        # 呼叫 Agent 處理對話（失敗回 HTTP 200 + status=failed）
        try:
            result = agent.handle_message(
                tools, sid, req.request_id, rev, req.user_message
            )
        except Exception:
            logger.exception("send_message_unexpected_error request_id=%r session_id=%r", req.request_id, sid)
            latest_rev = tools.get_session_state(ToolContext(session_id=sid))["revision"]
            result = AgentResult(
                request_id=req.request_id,
                session_id=sid,
                revision=latest_rev,
                status=AgentStatus.FAILED,
                message="助理服務暫時無法回應，已保留先前進度。",
                questions=[],
                plan=None,
                location=None,
                error=Error(
                    code="MODEL_UNAVAILABLE",
                    message="對話模型暫時無法使用，請稍後重試。",
                    retryable=True,
                    details={},
                ),
            )

        final_result = _persist_agent_turn(sid, req.request_id, result, user_message=req.user_message)
        backend.finish_http_request(
            req.request_id, payload_hash, 200, final_result.model_dump(mode="json")
        )
        return final_result
    except Exception:
        backend.abort_http_request(req.request_id)
        raise


def _persist_agent_turn(
    session_id: str, request_id: str, result: AgentResult, *, user_message: str | None = None
) -> AgentResult:
    """在回應前端前，保存 Agent 可見回覆與最新 pending_questions，並同步最終 revision。"""
    latest = tools.get_session_state(ToolContext(session_id=session_id))
    latest_rev = latest["revision"]

    reply_res = backend.append_message(
        ToolContext(
            session_id=session_id,
            operation_id=f"{request_id}:assistant_msg",
            expected_revision=latest_rev,
        ),
        MessageRole.ASSISTANT,
        result.message,
        request_id,
    )
    if reply_res["ok"]:
        latest_rev = reply_res["revision"]

    questions = result.questions if result.status in (AgentStatus.NEEDS_INPUT, AgentStatus.PLAN_READY) else None
    if user_message and result.status == AgentStatus.ANSWERED:
        state = latest["data"]
        if state and state["scene"] and state["pending_questions"]:
            scene = SceneAnalysis.model_validate(state["scene"])
            removed = reported_removed_item(scene.items, user_message)
            if removed:
                pending = [Question.model_validate(q) for q in state["pending_questions"]]
                outstanding = [q for q in pending if removed.item_id not in q.related_ids]
                if len(outstanding) != len(pending):
                    questions = outstanding
    if questions is not None:
        q_res = backend.set_pending_questions(
            ToolContext(
                session_id=session_id,
                operation_id=f"{request_id}:pending_q",
                expected_revision=latest_rev,
            ),
            questions,
        )
        if q_res["ok"]:
            latest_rev = q_res["revision"]

    return result.model_copy(update={"revision": latest_rev})


@app.post(
    "/api/v1/sessions/{sid}/steps/{step_id}/completion",
    status_code=200,
    response_model=CompleteStepResponse,
)
def complete_step(
    sid: str, step_id: str, req: CompleteStepRequest
) -> CompleteStepResponse:
    ctx = ToolContext(
        session_id=sid,
        operation_id=f"req:{req.request_id}",
        expected_revision=req.expected_revision,
    )
    res = user_actions.complete_step(ctx, req.plan_version, step_id)
    if not res["ok"]:
        _raise_from_tool_result(res, req.request_id)
    return CompleteStepResponse(
        request_id=req.request_id,
        session_id=sid,
        revision=res["revision"],
        step=res["data"]["step"],
        locations=[LocationRecord.model_validate(loc) for loc in res["data"]["locations"]],
    )


@app.post(
    "/api/v1/sessions/{sid}/locations/confirmations",
    status_code=200,
    response_model=ConfirmLocationResponse,
)
def confirm_item_location(
    sid: str, req: ConfirmLocationRequest
) -> ConfirmLocationResponse:
    ctx = ToolContext(
        session_id=sid,
        operation_id=f"req:{req.request_id}",
        expected_revision=req.expected_revision,
    )
    res = user_actions.confirm_item_location(ctx, req.item_id, req.region_id)
    if not res["ok"]:
        _raise_from_tool_result(res, req.request_id)
    return ConfirmLocationResponse(
        request_id=req.request_id,
        session_id=sid,
        revision=res["revision"],
        location=LocationRecord.model_validate(res["data"]),
    )


@app.get(
    "/api/v1/sessions/{sid}",
    status_code=200,
    response_model=SessionState,
)
def get_session(sid: str) -> SessionState:
    res = tools.get_session_state(ToolContext(session_id=sid))
    if not res["ok"]:
        _raise_from_tool_result(res)
    return SessionState.model_validate(res["data"])


@app.get(
    "/api/v1/sessions/{sid}/items/{item_id}/location",
    status_code=200,
    response_model=ItemLocationResponse,
)
def lookup_item_location(sid: str, item_id: str) -> ItemLocationResponse:
    res = tools.lookup_item_location(ToolContext(session_id=sid), item_id)
    if not res["ok"]:
        _raise_from_tool_result(res)
    data = res["data"]
    return ItemLocationResponse(
        session_id=sid,
        revision=res["revision"],
        item_id=data["item_id"],
        location=(
            LocationRecord.model_validate(data["location"])
            if data["location"] is not None
            else None
        ),
        suggested_region_id=data["suggested_region_id"],
    )
