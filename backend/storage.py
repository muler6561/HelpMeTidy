"""
backend/storage.py - Help Me Tidy SQLite 儲存層與 ToolBackend Adapter
實作組員 B 定義的 help_me_tidy.tools.ToolBackend 介面，可直接注入 Tools 與 UserActions，
並提供 HTTP 整合層所需的可信服務（圖片儲存、場景保存／確認、對話訊息、HTTP 層去重）。
"""

import hashlib
import json
import sqlite3
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from time import monotonic
from typing import Any, Callable, Dict, List, Optional, Tuple

from help_me_tidy.layout import placement_steps
from help_me_tidy.planning import fit_question
from help_me_tidy.scene import (
    Item,
    Question,
    SceneAnalysis,
    allocate_id,
    confirm_scene as core_confirm_scene,
)

from help_me_tidy.tools import (
    Record,
    State,
    ToolContext,
    ToolError,
    failure,
    store_plan,
    success,
)

from backend.schemas import ImageRef, LocationRecord, LocationSource, Message, MessageRole

# 圖片預設限制（FRONTEND_API.md 第 3 節）
MIN_IMAGES_PER_UPLOAD = 1
MAX_IMAGES_PER_UPLOAD = 5
MAX_IMAGE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MiB
ALLOWED_IMAGE_MIME_TYPES = {"image/jpeg", "image/png"}


def _detect_image_mime(content: bytes) -> Optional[str]:
    """依檔案實際二進位標頭判斷圖片格式（不信任檔名或 Content-Type）。"""
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


def _sha256_json(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _service_unavailable(revision: Optional[int] = None) -> dict:
    return {
        "ok": False,
        "data": None,
        "error": {
            "code": "SERVICE_UNAVAILABLE",
            "message": "資料庫暫時無法存取，無法確認寫入結果，請稍後重試。",
            "retryable": True,
            "details": {},
        },
        "revision": revision,
    }


class SQLiteBackend:
    """
    符合 help_me_tidy.tools.ToolBackend 契約的正式 SQLite 儲存實作。
    - 單一交易內原子提交狀態更新與 operation_id 去重紀錄
    - 圖片實體存於本機目錄（預設 data/images/），資料庫保留索引
    - 支援 ':memory:' 供單元測試使用
    """

    def __init__(
        self,
        db_path: str | Path = "data/help_me_tidy.db",
        images_dir: str | Path = "data/images",
    ) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = ":memory:" if self._is_memory else Path(db_path)
        self.images_dir = Path(images_dir)

        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)

        self._lock = RLock()
        # isolation_level=None 關閉隱式交易，由程式碼明確控制 BEGIN IMMEDIATE / COMMIT / ROLLBACK
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    record_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS operations (
                    operation_id TEXT PRIMARY KEY,
                    session_id TEXT,
                    name TEXT NOT NULL,
                    fingerprint_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS images (
                    image_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    file_path TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS http_requests (
                    request_id TEXT PRIMARY KEY,
                    payload_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    status_code INTEGER,
                    response_json TEXT,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ==========================================================================
    # 1. ToolBackend 核心契約（供 help_me_tidy.tools.Tools / UserActions 呼叫）
    # ==========================================================================

    def execute(
        self,
        context: ToolContext,
        name: str,
        payload: dict,
        write: bool,
        action: Callable[[Record], Tuple[Any, bool]],
    ) -> dict:
        """
        在單一 SQLite 交易中執行去重檢查、版本驗證、業務 action 與提交。
        """
        fingerprint_json = _canonical_json(
            {"context": context.model_dump(), "name": name, "payload": payload}
        )

        deadline = context.deadline
        if deadline is None:
            self._lock.acquire()
        elif not self._lock.acquire(timeout=max(0, deadline - monotonic())):
            return failure("EXECUTION_LIMIT", "等待 SQLite 交易時已達時限", None)
        try:
            tx_started = False
            current_revision: Optional[int] = None
            adjusted_timeout = False
            try:
                if deadline is not None:
                    remaining_ms = int((deadline - monotonic()) * 1000)
                    if remaining_ms <= 0:
                        return failure("EXECUTION_LIMIT", "SQLite 交易已達時限", None)
                    if remaining_ms < 5000:
                        self._conn.execute(f"PRAGMA busy_timeout={remaining_ms}")
                        adjusted_timeout = True
                self._conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                tx_started = True

                row = self._conn.execute(
                    "SELECT revision, record_json FROM sessions WHERE session_id = ?",
                    (context.session_id,),
                ).fetchone()
                current_revision = int(row["revision"]) if row else None

                # 1. 寫入操作先查去重紀錄（優先於 revision 檢查）
                if write:
                    if context.operation_id is None or context.expected_revision is None:
                        self._conn.execute("ROLLBACK")
                        return failure(
                            "INVALID_REQUEST",
                            "寫入需要 operation_id 與 expected_revision",
                            current_revision,
                        )
                    op_row = self._conn.execute(
                        "SELECT fingerprint_json, result_json FROM operations WHERE operation_id = ?",
                        (context.operation_id,),
                    ).fetchone()
                    if op_row is not None:
                        self._conn.execute("ROLLBACK")
                        if op_row["fingerprint_json"] != fingerprint_json:
                            return failure(
                                "IDEMPOTENCY_CONFLICT",
                                "同一操作 ID 不可更換內容",
                                current_revision,
                            )
                        return deepcopy(json.loads(op_row["result_json"]))

                # 2. 驗證 session 存在與 expected_revision
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return failure("SESSION_NOT_FOUND", "找不到工作階段", None)

                if write and context.expected_revision != current_revision:
                    self._conn.execute("ROLLBACK")
                    return failure("REVISION_CONFLICT", "請重新讀取最新狀態", current_revision)

                # 3. 反序列化獨立 Record 副本並執行 action
                working = Record.model_validate_json(row["record_json"])
                try:
                    data, changed = action(working)
                except ToolError as exc:
                    self._conn.execute("ROLLBACK")
                    return failure(exc.code, exc.message, current_revision, exc.details)

                # 4. 若有實際資料變更，遞增 revision 並寫回 sessions
                if write and changed:
                    working.state.revision += 1
                    self._conn.execute(
                        """
                        UPDATE sessions
                        SET revision = ?, record_json = ?, updated_at = ?
                        WHERE session_id = ?
                        """,
                        (
                            working.state.revision,
                            working.model_dump_json(),
                            _utc_now_iso(),
                            context.session_id,
                        ),
                    )

                result = success(data, working.state.revision)

                # 5. 寫入成功結果至去重表（與業務寫入同一交易提交）
                if write:
                    self._conn.execute(
                        """
                        INSERT INTO operations (
                            operation_id, session_id, name, fingerprint_json, result_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            context.operation_id,
                            context.session_id,
                            name,
                            fingerprint_json,
                            _canonical_json(result),
                            _utc_now_iso(),
                        ),
                    )

                if deadline is not None and monotonic() >= deadline:
                    self._conn.execute("ROLLBACK")
                    return failure("EXECUTION_LIMIT", "SQLite 交易已達時限", current_revision)
                self._conn.execute("COMMIT")
                return deepcopy(result)

            except sqlite3.Error:
                if tx_started:
                    try:
                        self._conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                return _service_unavailable(current_revision)
            except BaseException:
                if tx_started and self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            finally:
                if adjusted_timeout:
                    self._conn.execute("PRAGMA busy_timeout=5000")
        finally:
            self._lock.release()

    def create_session(
        self,
        scene: Optional[SceneAnalysis] = None,
        *,
        request_id: Optional[str] = None,
    ) -> dict:
        """
        建立新 session（初始 revision 為 0）。
        - 支援不帶 request_id 直接呼叫（相容組員 B 的 create_session(scene) 測試介面）
        - 帶入 request_id 時，於單一交易內保證冪等去重
        """
        op_id = f"req:{request_id}" if request_id else None
        fingerprint_json = _canonical_json(
            {
                "name": "create_session",
                "scene": scene.model_dump(mode="json") if scene else None,
            }
        )

        with self._lock:
            tx_started = False
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                tx_started = True

                if op_id is not None:
                    op_row = self._conn.execute(
                        "SELECT fingerprint_json, result_json FROM operations WHERE operation_id = ?",
                        (op_id,),
                    ).fetchone()
                    if op_row is not None:
                        self._conn.execute("ROLLBACK")
                        if op_row["fingerprint_json"] != fingerprint_json:
                            return failure(
                                "IDEMPOTENCY_CONFLICT",
                                "同一請求 ID 不可用於不同內容",
                                None,
                            )
                        return deepcopy(json.loads(op_row["result_json"]))

                state = State(session_id=allocate_id("session"), scene=deepcopy(scene))
                record = Record(state=state)
                now = _utc_now_iso()

                self._conn.execute(
                    """
                    INSERT INTO sessions (session_id, revision, record_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (state.session_id, 0, record.model_dump_json(), now),
                )

                result = success(state.model_dump(mode="json"), 0)

                if op_id is not None:
                    self._conn.execute(
                        """
                        INSERT INTO operations (
                            operation_id, session_id, name, fingerprint_json, result_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            op_id,
                            state.session_id,
                            "create_session",
                            fingerprint_json,
                            _canonical_json(result),
                            now,
                        ),
                    )

                self._conn.execute("COMMIT")
                return deepcopy(result)

            except sqlite3.Error:
                if tx_started:
                    try:
                        self._conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                return _service_unavailable(None)

    def history(self, session_id: str) -> dict:
        """可信驗收與稽核入口（不註冊為模型工具），回傳完整 Record JSON。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT record_json FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"找不到工作階段：{session_id}")
            return Record.model_validate_json(row["record_json"]).model_dump(mode="json")

    # ==========================================================================
    # 2. HTTP 整合層專用可信服務（圖片、場景、訊息、待回答問題）
    # ==========================================================================

    @staticmethod
    def _validate_scene_references(state: State, scene: SceneAnalysis) -> Optional[str]:
        session_img_ids = {img["image_id"] for img in state.images}
        for img_id in scene.image_ids:
            if img_id not in session_img_ids:
                return f"圖片 ID '{img_id}' 不屬於此工作階段。"

        item_ids = {i.item_id for i in scene.items}
        region_ids = {r.region_id for r in scene.regions}
        all_entity_ids = item_ids | region_ids | session_img_ids

        if len(item_ids) != len(scene.items):
            return "scene.items 包含重複的 item_id。"
        if len(region_ids) != len(scene.regions):
            return "scene.regions 包含重複的 region_id。"

        for item in scene.items:
            if item.observed_region_id and item.observed_region_id not in region_ids:
                return f"物品 '{item.item_id}' 引用了不存在的區域 '{item.observed_region_id}'。"

        for rel in scene.relations:
            if rel.item_id not in item_ids or rel.region_id not in region_ids:
                return f"空間關係引用了不存在的實體 ({rel.item_id}, {rel.region_id})。"

        for q in scene.questions:
            for rid in q.related_ids:
                if rid not in all_entity_ids:
                    return f"問題 '{q.question_id}' 引用了不存在的實體 '{rid}'。"
        return None

    def store_images(
        self, context: ToolContext, files: List[Dict[str, Any]]
    ) -> dict:
        """
        驗證 1-5 張 JPEG/PNG（依實際檔案內容判斷）且每張 <= 10 MiB，
        寫入本機硬碟與資料庫並更新 session.images。
        files 每項格式：{"content": bytes}（可選帶 "mime_type"）
        """
        fingerprints = [
            {
                "size_bytes": len(f.get("content", b"")),
                "sha256": hashlib.sha256(f.get("content", b"")).hexdigest(),
            }
            for f in files
        ]
        written_paths: List[Path] = []

        def action(record: Record) -> Tuple[List[dict], bool]:
            if not (MIN_IMAGES_PER_UPLOAD <= len(files) <= MAX_IMAGES_PER_UPLOAD):
                raise ToolError(
                    "INVALID_REQUEST",
                    f"每次上傳圖片數量須介於 {MIN_IMAGES_PER_UPLOAD} 至 {MAX_IMAGES_PER_UPLOAD} 張。",
                )

            session_dir = self.images_dir / context.session_id
            session_dir.mkdir(parents=True, exist_ok=True)
            now = _utc_now_iso()
            new_refs: List[dict] = []

            for f in files:
                content: bytes = f.get("content", b"")
                size_bytes = len(content)
                if size_bytes <= 0 or size_bytes > MAX_IMAGE_SIZE_BYTES:
                    raise ToolError(
                        "IMAGE_TOO_LARGE",
                        f"圖片大小必須介於 1 byte 至 {MAX_IMAGE_SIZE_BYTES} bytes。",
                    )

                detected_mime = _detect_image_mime(content)
                if detected_mime not in ALLOWED_IMAGE_MIME_TYPES:
                    raise ToolError(
                        "UNSUPPORTED_IMAGE_TYPE",
                        "不支援的圖片檔案內容（僅接受 JPEG 與 PNG）。",
                    )

                img_id = allocate_id("img")
                ext = "jpg" if detected_mime == "image/jpeg" else "png"
                file_path = session_dir / f"{img_id}.{ext}"
                file_path.write_bytes(content)
                written_paths.append(file_path)

                self._conn.execute(
                    """
                    INSERT INTO images (
                        image_id, session_id, mime_type, size_bytes, file_path, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        img_id,
                        context.session_id,
                        detected_mime,
                        size_bytes,
                        str(file_path),
                        now,
                    ),
                )

                ref = ImageRef(
                    image_id=img_id, mime_type=detected_mime, size_bytes=size_bytes
                ).model_dump(mode="json")
                new_refs.append(ref)

            record.state.images.extend(new_refs)
            return new_refs, True

        result = self.execute(
            context, "store_images", {"files": fingerprints}, True, action
        )
        # 若交易失敗或回滾，清理剛剛寫出的孤立圖片檔
        if not result["ok"]:
            for path in written_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        return result

    def get_image_bytes(self, session_id: str, image_id: str) -> Optional[bytes]:
        """可信圖片讀取器：依 session_id 與 image_id 從硬碟讀取原始圖片位元組。"""
        image = self.get_image(session_id, image_id)
        return image[1] if image is not None else None

    def get_image(self, session_id: str, image_id: str) -> Optional[Tuple[str, bytes]]:
        """取得指定工作階段的圖片 MIME 類型及原始內容。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT mime_type, file_path FROM images WHERE session_id = ? AND image_id = ?",
                (session_id, image_id),
            ).fetchone()
        if row is None:
            return None
        try:
            return row["mime_type"], Path(row["file_path"]).read_bytes()
        except FileNotFoundError:
            return None

    def save_scene(self, context: ToolContext, scene: SceneAnalysis) -> dict:
        """保存初始分析結果（confirmed 強制設為 False），僅允許於初始計畫前呼叫。"""

        def action(record: Record) -> Tuple[dict, bool]:
            if record.state.current_plan is not None:
                raise ToolError("PLAN_ALREADY_EXISTS", "已建立計畫，不可再重新保存初始場景。")

            ref_err = self._validate_scene_references(record.state, scene)
            if ref_err:
                raise ToolError("INVALID_REFERENCE", ref_err)

            saved = scene.model_copy(deep=True)
            saved.confirmed = False
            record.state.scene = saved
            return saved.model_dump(mode="json"), True

        return self.execute(
            context, "save_scene", {"scene": scene.model_dump(mode="json")}, True, action
        )

    def confirm_scene(self, context: ToolContext, scene: SceneAnalysis) -> dict:
        """確認或修正初始辨識結果；保留既有物品與區域 ID，成功後強制設 confirmed=True。"""

        def action(record: Record) -> Tuple[dict, bool]:
            if record.state.current_plan is not None:
                raise ToolError("PLAN_ALREADY_EXISTS", "已建立計畫，不可再修改初始場景。")
            if record.state.scene is None:
                raise ToolError("INVALID_SCENE", "尚未進行照片分析，無法確認場景。")

            try:
                confirmed = core_confirm_scene(record.state.scene, scene)
            except ValueError as exc:
                raise ToolError("INVALID_SCENE", str(exc)) from None

            ref_err = self._validate_scene_references(record.state, confirmed)
            if ref_err:
                raise ToolError("INVALID_REFERENCE", ref_err)

            record.state.scene = confirmed
            return confirmed.model_dump(mode="json"), True

        return self.execute(
            context,
            "confirm_scene",
            {"scene": scene.model_dump(mode="json")},
            True,
            action,
        )

    def rename_item(
        self, context: ToolContext, item_id: str, new_name: str
    ) -> dict:
        """修改場景中指定物品的名稱，並同步更新現行計畫步驟描述。"""

        def action(record: Record) -> Tuple[dict, bool]:
            if record.state.scene is None:
                raise ToolError("INVALID_SCENE", "尚未建立場景，無法修改物品名稱。")
            cleaned = new_name.strip()
            if not cleaned:
                raise ToolError("INVALID_REQUEST", "物品名稱不可為空白。")

            target = next(
                (i for i in record.state.scene.items if i.item_id == item_id), None
            )
            if target is None:
                raise ToolError("ITEM_NOT_FOUND", f"找不到物品 '{item_id}'。")

            if any(
                i.item_id != item_id and i.name == cleaned
                for i in record.state.scene.items
            ):
                raise ToolError("INVALID_REQUEST", f"已存在名稱為「{cleaned}」的物品。")

            if target.name == cleaned:
                return target.model_dump(mode="json"), False

            old_name = target.name
            target.name = cleaned
            plan = record.state.current_plan
            if plan and any(a.item_id == item_id for a in plan.assignments):
                candidate = plan.model_copy(deep=True)
                assigned = next(a for a in candidate.assignments if a.item_id == item_id)
                assigned.reason = assigned.reason.replace(f'「{old_name}」', f'「{cleaned}」')
                has_cell = any(p.item_id == item_id for p in candidate.placements)
                if not has_cell:
                    for step in candidate.steps:
                        if item_id in step.item_ids and step.status == 'pending' and old_name in step.instruction:
                            step.instruction = step.instruction.replace(old_name, cleaned)
                            step.step_id = allocate_id('step')
                if plan.placements:
                    candidate.plan_version += 1
                    candidate.based_on_revision = record.state.revision
                    candidate.change_reason = '依物品更名更新擺放步驟。'
                    candidate.pending_confirmations = [
                        text.replace(f'「{old_name}」', f'「{cleaned}」')
                        for text in candidate.pending_confirmations
                    ]
                    candidate.steps = placement_steps(record.state.scene, candidate)
                    store_plan(record, candidate)
                else:
                    record.state.current_plan = candidate

            return target.model_dump(mode="json"), True

        return self.execute(
            context,
            "rename_item",
            {"item_id": item_id, "name": new_name},
            True,
            action,
        )

    def add_item(
        self, context: ToolContext, name: str, region_id: Optional[str] = None
    ) -> dict:
        """在場景確認後新增物品（可同時指定已確認放置區域）。"""

        def action(record: Record) -> Tuple[dict, bool]:
            if record.state.scene is None or not record.state.scene.confirmed:
                raise ToolError("SCENE_NOT_CONFIRMED", "請先確認場景後再新增物品。")
            cleaned = name.strip()
            if not cleaned:
                raise ToolError("INVALID_REQUEST", "物品名稱不可為空白。")
            if any(i.name == cleaned for i in record.state.scene.items):
                raise ToolError("INVALID_REQUEST", f"已存在名稱為「{cleaned}」的物品。")
            if region_id is not None and not any(
                r.region_id == region_id for r in record.state.scene.regions
            ):
                raise ToolError("INVALID_REFERENCE", f"找不到區域 '{region_id}'。")

            new_item = Item(
                item_id=allocate_id("item"),
                name=cleaned,
                observed_region_id=region_id,
                observation="使用者手動新增",
                needs_confirmation=False,
            )
            record.state.scene.items.append(new_item)

            loc_dump = None
            if region_id is not None:
                loc_rec = LocationRecord(
                    item_id=new_item.item_id,
                    region_id=region_id,
                    confirmed_at=datetime.now(timezone.utc),
                    source=LocationSource.USER_CONFIRMATION,
                    step_id=None,
                ).model_dump(mode="json")
                record.state.locations.append(loc_rec)
                loc_dump = loc_rec

            return {
                "item": new_item.model_dump(mode="json"),
                "location": loc_dump,
            }, True

        return self.execute(
            context,
            "add_item",
            {"name": name, "region_id": region_id},
            True,
            action,
        )

    def remove_item(self, context: ToolContext, item_id: str) -> dict:
        """從場景、位置紀錄、需求與現行計畫中刪除指定物品。"""

        def action(record: Record) -> Tuple[dict, bool]:
            if record.state.scene is None:
                raise ToolError("INVALID_SCENE", "尚未建立場景，無法刪除物品。")
            target = next(
                (i for i in record.state.scene.items if i.item_id == item_id), None
            )
            if target is None:
                raise ToolError("ITEM_NOT_FOUND", f"找不到物品 '{item_id}'。")

            record.state.scene.items = [
                i for i in record.state.scene.items if i.item_id != item_id
            ]
            record.state.scene.relations = [
                r for r in record.state.scene.relations if r.item_id != item_id
            ]

            def _clean_qs(qs):
                out = []
                for q in qs:
                    if q.related_ids:
                        kept = [x for x in q.related_ids if x != item_id]
                        if not kept:
                            continue
                        q = q.model_copy(update={"related_ids": kept})
                    out.append(q)
                return out

            record.state.scene.questions = _clean_qs(record.state.scene.questions)
            record.state.pending_questions = _clean_qs(record.state.pending_questions)
            record.state.requirements.questions = _clean_qs(
                record.state.requirements.questions
            )

            cleaned_entries = []
            for ent in record.state.requirements.entries:
                if ent.item_ids:
                    kept = [x for x in ent.item_ids if x != item_id]
                    if not kept:
                        continue
                    ent = ent.model_copy(update={"item_ids": kept})
                cleaned_entries.append(ent)
            record.state.requirements.entries = cleaned_entries

            record.state.locations = [
                loc
                for loc in record.state.locations
                if (loc["item_id"] if isinstance(loc, dict) else loc.item_id) != item_id
            ]

            plan = record.state.current_plan
            assignment = next((a for a in plan.assignments if a.item_id == item_id), None) if plan else None
            if assignment:
                candidate = plan.model_copy(deep=True)
                candidate.assignments = [a for a in candidate.assignments if a.item_id != item_id]
                candidate.placements = [p for p in candidate.placements if p.item_id != item_id]
                if not candidate.assignments:
                    record.state.current_plan = None
                else:
                    steps = []
                    for step in candidate.steps:
                        kept = [item for item in step.item_ids if item != item_id]
                        if not kept:
                            continue
                        if kept != step.item_ids:
                            names = '、'.join(i.name for i in record.state.scene.items if i.item_id in kept)
                            step.item_ids = kept
                            if step.status == 'pending':
                                region = next(r for r in record.state.scene.regions if r.region_id == step.target_region_id)
                                step.instruction = f'把「{names}」整理到「{region.name}」。'
                                step.step_id = allocate_id('step')
                        steps.append(step)
                    candidate.steps = steps
                    region = next(r for r in record.state.scene.regions if r.region_id == assignment.region_id)
                    warning = fit_question(target.name, region.name)
                    candidate.pending_confirmations = [t for t in candidate.pending_confirmations if t != warning]
                    if plan.placements and all(step.step_id not in record.completions or
                                               item_id not in step.item_ids or len(step.item_ids) == 1
                                               for step in plan.steps):
                        candidate.plan_version += 1
                        candidate.based_on_revision = record.state.revision
                        candidate.change_reason = '依物品清單更新擺放步驟。'
                        candidate.steps = placement_steps(record.state.scene, candidate, regions={region.region_id})
                        store_plan(record, candidate)
                    else:
                        # Legacy grouped completions retain their historical completion ID.
                        candidate.steps = placement_steps(record.state.scene, candidate, regions={region.region_id})
                        record.state.current_plan = candidate

            return {"deleted_item_id": item_id}, True

        return self.execute(
            context,
            "remove_item",
            {"item_id": item_id},
            True,
            action,
        )

    def append_message(
        self,
        context: ToolContext,
        role: MessageRole,
        text: str,
        request_id: str,
    ) -> dict:
        """保存可見對話訊息至 session.messages。"""

        def action(record: Record) -> Tuple[dict, bool]:
            msg = Message(
                message_id=allocate_id("msg"),
                role=role,
                text=text,
                created_at=datetime.now(timezone.utc),
                request_id=request_id,
            ).model_dump(mode="json")
            record.state.messages.append(msg)
            return msg, True

        return self.execute(
            context,
            "append_message",
            {"role": role.value, "text": text, "request_id": request_id},
            True,
            action,
        )

    def set_pending_questions(
        self, context: ToolContext, questions: List[Question]
    ) -> dict:
        """替換目前待回答問題集合。"""

        def action(record: Record) -> Tuple[List[dict], bool]:
            entities = {img["image_id"] for img in record.state.images}
            if record.state.scene:
                entities |= {i.item_id for i in record.state.scene.items}
                entities |= {r.region_id for r in record.state.scene.regions}

            for q in questions:
                if any(rid not in entities for rid in q.related_ids):
                    raise ToolError(
                        "INVALID_REFERENCE",
                        f"問題 '{q.question_id}' 引用了不存在的實體 ID。",
                    )

            record.state.pending_questions = [q.model_copy(deep=True) for q in questions]
            return [q.model_dump(mode="json") for q in record.state.pending_questions], True

        return self.execute(
            context,
            "set_pending_questions",
            {"questions": [q.model_dump(mode="json") for q in questions]},
            True,
            action,
        )

    # ==========================================================================
    # 3. HTTP 複合路由去重持久化（供 main.py 的 /analysis, /plans, /messages 使用）
    # ==========================================================================

    def begin_http_request(
        self, request_id: str, payload: Any
    ) -> Tuple[Optional[Tuple[int, dict]], str]:
        """
        檢查 HTTP 層 request_id：
        - 已完成且內容一致 -> 回傳 ((status_code, response_body), payload_hash)
        - 內容不同 -> 回傳 ((409, IDEMPOTENCY_CONFLICT), payload_hash)
        - 執行中 -> 回傳 ((409, REQUEST_IN_PROGRESS), payload_hash)
        - 全新請求 -> 標記為 in_progress，回傳 (None, payload_hash)
        """
        payload_hash = _sha256_json(payload)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT payload_hash, status, status_code, response_json FROM http_requests WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
                if row is not None:
                    if row["payload_hash"] == payload_hash and row["status"] == "retryable":
                        self._conn.execute(
                            "UPDATE http_requests SET status = 'in_progress', updated_at = ? WHERE request_id = ?",
                            (_utc_now_iso(), request_id),
                        )
                        self._conn.execute("COMMIT")
                        return None, payload_hash
                    self._conn.execute("ROLLBACK")
                    if row["payload_hash"] != payload_hash:
                        return (
                            (
                                409,
                                {
                                    "request_id": request_id,
                                    "error": {
                                        "code": "IDEMPOTENCY_CONFLICT",
                                        "message": "相同的 request_id 不可用於不同請求內容。",
                                        "retryable": False,
                                        "details": {},
                                    },
                                },
                            ),
                            payload_hash,
                        )
                    if row["status"] == "in_progress":
                        return (
                            (
                                409,
                                {
                                    "request_id": request_id,
                                    "error": {
                                        "code": "REQUEST_IN_PROGRESS",
                                        "message": "本次操作仍在執行中，請稍後以原 request_id 重試。",
                                        "retryable": True,
                                        "details": {},
                                    },
                                },
                            ),
                            payload_hash,
                        )
                    return (
                        (int(row["status_code"]), json.loads(row["response_json"])),
                        payload_hash,
                    )

                self._conn.execute(
                    """
                    INSERT INTO http_requests (request_id, payload_hash, status, updated_at)
                    VALUES (?, ?, 'in_progress', ?)
                    """,
                    (request_id, payload_hash, _utc_now_iso()),
                )
                self._conn.execute("COMMIT")
                return None, payload_hash
            except sqlite3.Error:
                self._conn.execute("ROLLBACK")
                raise

    def finish_http_request(
        self, request_id: str, payload_hash: str, status_code: int, body: dict
    ) -> None:
        """保存成功的 HTTP 複合路由回應供後續重播。"""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """
                    UPDATE http_requests
                    SET payload_hash = ?, status = 'completed', status_code = ?, response_json = ?, updated_at = ?
                    WHERE request_id = ?
                    """,
                    (
                        payload_hash,
                        status_code,
                        _canonical_json(body),
                        _utc_now_iso(),
                        request_id,
                    ),
                )
                self._conn.execute("COMMIT")
            except sqlite3.Error:
                self._conn.execute("ROLLBACK")
                raise

    def abort_http_request(self, request_id: str, *, retain_for_retry: bool = False) -> None:
        """複合路由失敗時清除 in_progress 標記，避免鎖死同一 request_id。"""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if retain_for_retry:
                    self._conn.execute(
                        "UPDATE http_requests SET status = 'retryable', updated_at = ? "
                        "WHERE request_id = ? AND status = 'in_progress'",
                        (_utc_now_iso(), request_id),
                    )
                else:
                    self._conn.execute(
                        "DELETE FROM http_requests WHERE request_id = ? AND status = 'in_progress'",
                        (request_id,),
                    )
                self._conn.execute("COMMIT")
            except sqlite3.Error:
                self._conn.execute("ROLLBACK")
                raise
