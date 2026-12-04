"""Gemini transport for the FastAPI analysis, planning and conversation endpoints."""

import logging
import os

from dotenv import load_dotenv
from google import genai
from google.genai import types

from help_me_tidy.agent import Agent
from help_me_tidy.analysis import analyze_images
from help_me_tidy.execution import Budget, RunStopped

from backend.schemas import AgentResult, Error

load_dotenv(override=True)
logger = logging.getLogger("help_me_tidy.gemini")
if not logger.handlers:
    logger.addHandler(logging.StreamHandler())
logger.setLevel(logging.INFO)
logger.propagate = False


def gemini_settings():
    load_dotenv(override=True)
    key = os.getenv("GEMINI_API_KEY", "").strip()
    model = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    try:
        timeout_ms = int(os.getenv("GEMINI_TIMEOUT_MS", "60000"))
    except ValueError:
        timeout_ms = 0
    if not key or not model or not 1 <= timeout_ms <= 120_000:
        raise RunStopped("MODEL_CONFIGURATION", "Gemini 金鑰、模型或逾時設定不完整。")
    return key, model, timeout_ms


def gemini_client(key, timeout_ms):
    return genai.Client(api_key=key, vertexai=False, http_options=types.HttpOptions(
        timeout=timeout_ms, retry_options=types.HttpRetryOptions(attempts=1)))


def close_client(client):
    close = getattr(client, "close", None)
    if close is not None:
        close()


class HybridAgent:
    """Use Gemini for conversation and observation, and SQLite tools for authoritative actions."""

    def analyze_scene(self, session_id, images, image_bytes_map, user_message, *, request_id=None):
        key, model, timeout_ms = gemini_settings()
        client = gemini_client(key, timeout_ms)
        # Reserve time for provider file cleanup within the overall analysis limit.
        budget = Budget(6, 10, 117, request_id=request_id, request_logger=logger)
        try:
            return analyze_images(client,
                [(img.image_id, img.mime_type, image_bytes_map[img.image_id]) for img in images],
                user_message, model=model, budget=budget, model_timeout_ms=timeout_ms)
        finally:
            close_client(client)

    def create_plan(self, tools_client, session_id, request_id, expected_revision, user_message):
        return self.run_turn(tools_client, session_id, request_id, expected_revision, user_message,
                             initial_plan=True)

    def handle_message(self, tools_client, session_id, request_id, expected_revision, user_message):
        return self.run_turn(tools_client, session_id, request_id, expected_revision, user_message,
                             initial_plan=False)

    def run_turn(self, tools_client, session_id, request_id, expected_revision, user_message, *, initial_plan):
        try:
            key, model, timeout_ms = gemini_settings()
        except RunStopped as exc:
            return AgentResult(request_id=request_id, session_id=session_id, revision=expected_revision,
                               status="failed", message=str(exc),
                               error=Error(code=exc.code, message=str(exc), retryable=exc.retryable))
        client = gemini_client(key, timeout_ms)
        try:
            result = Agent(tools_client, client, model=model, model_timeout_ms=timeout_ms,
                           contextual=True, request_logger=logger).handle_message(
                session_id, user_message, request_id=request_id, expected_revision=expected_revision,
                initial_plan=initial_plan)
            return AgentResult.model_validate(result.model_dump(mode="json"))
        finally:
            close_client(client)