"""
backend/schemas.py - Help Me Tidy HTTP 整合層資料模型
核心領域模型（SceneAnalysis, Question, Plan, PlanStep, Assignment, Requirement, Requirements, State）
直接從組員 B 的 help_me_tidy 匯入，確保全專案只有一份定義。
本檔僅保留 HTTP 層專用的請求、回應與細部紀錄模型（FRONTEND_API.md）。
"""

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import AwareDatetime, BaseModel, Field, model_validator

# 直接匯入組員 B 的核心模型（單一事實來源）
from help_me_tidy.layout import Placement
from help_me_tidy.scene import Item, Question, SceneAnalysis
from help_me_tidy.tools import (
    Assignment,
    Plan,
    PlanStep,
    Requirement,
    Requirements,
    State,
)


# ==============================================================================
# 1. HTTP 層專用列舉
# ==============================================================================


class LocationSource(str, Enum):
    STEP_COMPLETION = "step_completion"
    USER_CONFIRMATION = "user_confirmation"


class AgentStatus(str, Enum):
    NEEDS_INPUT = "needs_input"
    PLAN_READY = "plan_ready"
    ANSWERED = "answered"
    FAILED = "failed"


class MessageRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"


# ==============================================================================
# 2. HTTP 層共用模型（補齊 help_me_tidy.tools.State 中宣告為 dict 的欄位）
# ==============================================================================


class Error(BaseModel):
    """標準錯誤結構（不得包含金鑰、原始堆疊或模型隱藏推理）"""

    code: str
    message: str
    retryable: bool
    details: Dict[str, Any] = Field(default_factory=dict)


class ImageRef(BaseModel):
    """已上傳且屬於該 session 的圖片引用（不含本機路徑或 base64）"""

    image_id: str
    mime_type: str
    size_bytes: int = Field(..., ge=0)


class LocationRecord(BaseModel):
    item_id: str
    region_id: str
    confirmed_at: AwareDatetime
    source: LocationSource
    step_id: Optional[str] = None

    @model_validator(mode="after")
    def check_source_step_id(self) -> "LocationRecord":
        if self.source == LocationSource.USER_CONFIRMATION and self.step_id is not None:
            raise ValueError("直接確認位置 (user_confirmation) 時，step_id 必須為 null")
        if self.source == LocationSource.STEP_COMPLETION and not self.step_id:
            raise ValueError("步驟完成確認 (step_completion) 時，step_id 不可為空")
        return self


class Message(BaseModel):
    message_id: str
    role: MessageRole
    text: str
    created_at: AwareDatetime
    request_id: str


class AgentResult(BaseModel):
    """POST /plans 與 POST /messages 的統一回傳格式"""

    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    status: AgentStatus
    message: str
    questions: List[Question] = Field(default_factory=list)
    plan: Optional[Plan] = None
    location: Optional[LocationRecord] = None
    error: Optional[Error] = None

    @model_validator(mode="after")
    def check_status_contract(self) -> "AgentResult":
        if self.status == AgentStatus.FAILED:
            if self.error is None:
                raise ValueError("status 為 failed 時，error 不可為 null")
        else:
            if self.error is not None:
                raise ValueError("非 failed 狀態時，error 必須為 null")

        if self.status == AgentStatus.NEEDS_INPUT and not self.questions:
            raise ValueError("status 為 needs_input 時，questions 至少須包含一題")
        if self.status == AgentStatus.PLAN_READY and self.plan is None:
            raise ValueError("status 為 plan_ready 時，必須提供已保存的 plan")
        return self


class SessionState(BaseModel):
    """GET /sessions/{sid} 回傳的完整會話狀態（對齊 help_me_tidy.tools.State）"""

    session_id: str
    revision: int = Field(default=0, ge=0)
    images: List[ImageRef] = Field(default_factory=list)
    scene: Optional[SceneAnalysis] = None
    requirements: Requirements = Field(
        default_factory=lambda: Requirements(entries=[], questions=[])
    )
    current_plan: Optional[Plan] = None
    locations: List[LocationRecord] = Field(default_factory=list)
    pending_questions: List[Question] = Field(default_factory=list)
    messages: List[Message] = Field(default_factory=list)


# ==============================================================================
# 3. 前端 HTTP API 請求與回應模型（FRONTEND_API.md 第 3、5 節）
# ==============================================================================


class HttpErrorResponse(BaseModel):
    """非 2xx HTTP 回應的固定錯誤格式"""

    request_id: str
    error: Error


class CreateSessionRequest(BaseModel):
    request_id: str


class CreateSessionResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(default=0, ge=0)


class UploadImagesResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    images: List[ImageRef]


class AnalyzeSceneRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    image_ids: List[str] = Field(..., min_length=1, max_length=5)
    user_message: str


class ConfirmSceneRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    scene: SceneAnalysis


class SceneResponse(BaseModel):
    """POST /analysis 與 PUT /scene/confirmation 的成功回傳格式"""

    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    scene: SceneAnalysis


class CreatePlanRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    user_message: str


class SendMessageRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    user_message: str


class SaveLayoutRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    plan_version: int = Field(..., ge=1)
    region_id: str
    placements: List[Placement]


class SaveLayoutResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    plan: Plan


class CompleteStepRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    plan_version: int = Field(..., ge=1)


class CompleteStepResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    step: PlanStep
    locations: List[LocationRecord]


class ConfirmLocationRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    item_id: str
    region_id: str


class ConfirmLocationResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    location: LocationRecord


class RenameItemRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    name: str


class RenameItemResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    item: Item


class AddItemRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)
    name: str
    region_id: Optional[str] = None


class AddItemResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    item: Item
    location: Optional[LocationRecord] = None


class DeleteItemRequest(BaseModel):
    request_id: str
    expected_revision: int = Field(..., ge=0)


class DeleteItemResponse(BaseModel):
    request_id: str
    session_id: str
    revision: int = Field(..., ge=0)
    deleted_item_id: str


class ItemLocationResponse(BaseModel):
    """GET /sessions/{sid}/items/{item_id}/location 的成功回傳格式"""

    session_id: str
    revision: int = Field(..., ge=0)
    item_id: str
    location: Optional[LocationRecord] = None
    suggested_region_id: Optional[str] = None


__all__ = [
    # 匯入自 help_me_tidy
    "Item",
    "Question",
    "SceneAnalysis",
    "Assignment",
    "Plan",
    "PlanStep",
    "Requirement",
    "Requirements",
    "State",
    # HTTP 層定義
    "LocationSource",
    "AgentStatus",
    "MessageRole",
    "Error",
    "ImageRef",
    "LocationRecord",
    "Message",
    "AgentResult",
    "SessionState",
    "HttpErrorResponse",
    "CreateSessionRequest",
    "CreateSessionResponse",
    "UploadImagesResponse",
    "AnalyzeSceneRequest",
    "ConfirmSceneRequest",
    "SceneResponse",
    "CreatePlanRequest",
    "SendMessageRequest",
    "CompleteStepRequest",
    "CompleteStepResponse",
    "ConfirmLocationRequest",
    "ConfirmLocationResponse",
    "RenameItemRequest",
    "RenameItemResponse",
    "AddItemRequest",
    "AddItemResponse",
    "DeleteItemRequest",
    "DeleteItemResponse",
    "ItemLocationResponse",
]
