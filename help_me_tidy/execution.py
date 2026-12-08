"""Budgets and transport retry policy for one Agent message."""

import logging
import math
import time
from concurrent.futures import Future, wait
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Thread

import httpx
from google.genai import errors, types

try:
    import openai
except ImportError:
    openai = None

logger = logging.getLogger(__name__)

MAX_RETRIES = 2
MAX_CORRECTIONS = 2
TEMPORARY_HTTP_STATUS = {408, 429, 500, 502, 503, 504}


class RunStopped(Exception):
    def __init__(self, code, message, *, retryable=False, details=None):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = details or {}


def timeout_stop():
    return RunStopped('EXECUTION_LIMIT', '已達本輪時間上限，未完成的操作已停止。')


def retry_after(exc):
    """Read HTTP Retry-After (seconds or date) and Google's RPC RetryInfo."""
    delays = []
    response = getattr(exc, 'response', None)
    headers = getattr(response, 'headers', None)
    header = headers.get('Retry-After') if headers is not None else None
    if header:
        try:
            delays.append(float(header))
        except ValueError:
            try:
                delays.append((parsedate_to_datetime(header).astimezone(timezone.utc)
                               - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    details_obj = getattr(exc, 'details', None)
    body = details_obj if isinstance(details_obj, dict) else {}
    error = body.get('error', body)
    info = error.get('details') if isinstance(error, dict) else None
    if isinstance(info, list):
        for entry in info:
            if isinstance(entry, dict) and entry.get('@type') == 'type.googleapis.com/google.rpc.RetryInfo':
                delay = entry.get('retryDelay')
                if isinstance(delay, str) and delay.endswith('s'):
                    try:
                        delays.append(float(delay[:-1]))
                    except ValueError:
                        pass
    return max((d for d in delays if math.isfinite(d) and d >= 0), default=0)


class Budget:
    def __init__(self, rounds, tools, seconds, *, request_id=None, request_logger=None):
        self.deadline = time.monotonic() + seconds
        self.max_rounds, self.max_tools = rounds, tools
        self.rounds = self.tools = self.retries = 0
        self.request_id = request_id
        self.request_logger = request_logger or logger

    def remaining(self):
        return self.deadline - time.monotonic()

    def check_time(self):
        if self.remaining() <= 0:
            raise timeout_stop()

    def use_tool(self):
        self.check_time()
        if self.tools >= self.max_tools:
            raise RunStopped('EXECUTION_LIMIT', '已達本輪工具執行上限。')
        self.tools += 1

    def run(self, action):
        self.check_time()
        future = Future()

        def invoke():
            try:
                self.check_time()
                future.set_result(action())
            except BaseException as exc:
                future.set_exception(exc)

        Thread(target=invoke, daemon=True).start()
        if not wait((future,), timeout=max(0, self.remaining())).done:
            raise timeout_stop()
        return future.result()

    def generate(self, client, model, contents, config, model_timeout_ms):
        def request():
            timeout_ms = int(self.remaining() * 1000)
            if timeout_ms < 1:
                raise timeout_stop()
            options = types.HttpOptions(timeout=min(timeout_ms, model_timeout_ms),
                                        retry_options=types.HttpRetryOptions(attempts=1))
            return client.models.generate_content(
                model=model, contents=contents, config=config.model_copy(update={'http_options': options}))

        while True:
            self.check_time()
            if self.rounds >= self.max_rounds:
                raise RunStopped('EXECUTION_LIMIT', '已達本輪模型呼叫上限。')
            self.rounds += 1
            try:
                response = self.model_attempt(request, model)
                self.check_time()
                return response
            except errors.APIError as exc:
                status = exc.code
                details = {'http_status': status}
                if status not in TEMPORARY_HTTP_STATUS:
                    reasons = {400: '模型請求、金鑰或設定無效。', 401: '金鑰驗證失敗。',
                               403: '金鑰或模型權限不足。', 404: '模型不存在或無法存取。'}
                    raise RunStopped('MODEL_UNAVAILABLE', reasons.get(status, '模型拒絕本次請求。'),
                                     details=details) from None
                delay = max(2 ** self.retries, retry_after(exc))
                if status == 429:
                    details['retry_after_seconds'] = delay
                    stop = RunStopped('RATE_LIMITED', '模型服務目前限流，請依等待時間稍後重試。',
                                      retryable=True, details=details)
                    if delay + .001 > self.remaining() or self.rounds >= self.max_rounds:
                        raise stop from None
                elif status == 408:
                    stop = RunStopped('MODEL_TIMEOUT', '模型請求逾時。', retryable=True, details=details)
                else:
                    stop = RunStopped('MODEL_UNAVAILABLE', '模型服務暫時無法回應。',
                                      retryable=True, details=details)
            except (TimeoutError, httpx.TimeoutException):
                delay = 2 ** self.retries
                stop = RunStopped('MODEL_TIMEOUT', '模型請求逾時。', retryable=True)
            except (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError):
                delay = 2 ** self.retries
                stop = RunStopped('MODEL_UNAVAILABLE', '暫時無法連線至模型服務。', retryable=True)
            if self.retries >= MAX_RETRIES:
                raise stop
            if delay + .001 > self.remaining():
                raise timeout_stop()
            if self.rounds >= self.max_rounds:
                raise RunStopped('EXECUTION_LIMIT', '已達本輪模型呼叫上限。')
            self.retries += 1
            logger.info('agent_model_retry reason=%s delay_seconds=%s', stop.code, delay)
            time.sleep(delay)

    def generate_openai(self, client, model, messages, tools, model_timeout_ms, *,
                        temperature=0.1, response_format=None):
        def request():
            timeout_s = min(self.remaining(), model_timeout_ms / 1000.0)
            if timeout_s <= 0:
                raise timeout_stop()
            kwargs = {
                'model': model,
                'messages': messages,
                'timeout': timeout_s,
                'extra_body': {'chat_template_kwargs': {'enable_thinking': False}},
            }
            if temperature is not None:
                kwargs['temperature'] = temperature
            if response_format is not None:
                kwargs['response_format'] = response_format
            if tools:
                kwargs['tools'] = tools
                kwargs['tool_choice'] = 'auto'
            return client.chat.completions.create(**kwargs)

        status_errors = (openai.APIStatusError,) if openai and hasattr(openai, 'APIStatusError') else ()
        timeout_errors = (TimeoutError, httpx.TimeoutException) + (
            (openai.APITimeoutError,) if openai and hasattr(openai, 'APITimeoutError') else ()
        )
        conn_errors = (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError) + (
            (openai.APIConnectionError,) if openai and hasattr(openai, 'APIConnectionError') else ()
        )

        while True:
            self.check_time()
            if self.rounds >= self.max_rounds:
                raise RunStopped('EXECUTION_LIMIT', '已達本輪模型呼叫上限。')
            self.rounds += 1
            try:
                response = self.model_attempt(request, model)
                self.check_time()
                return response
            except status_errors as exc:
                status = getattr(exc, 'status_code', None)
                details = {'http_status': status}
                if status not in TEMPORARY_HTTP_STATUS:
                    reasons = {400: '模型請求、金鑰或設定無效。', 401: '金鑰驗證失敗。',
                               403: '金鑰或模型權限不足。', 404: '模型不存在或無法存取。'}
                    raise RunStopped('MODEL_UNAVAILABLE', reasons.get(status, '模型拒絕本次請求。'),
                                     details=details) from None
                delay = max(2 ** self.retries, retry_after(exc))
                if status == 429:
                    details['retry_after_seconds'] = delay
                    stop = RunStopped('RATE_LIMITED', '模型服務目前限流，請依等待時間稍後重試。',
                                      retryable=True, details=details)
                    if delay + .001 > self.remaining() or self.rounds >= self.max_rounds:
                        raise stop from None
                elif status == 408:
                    stop = RunStopped('MODEL_TIMEOUT', '模型請求逾時。', retryable=True, details=details)
                else:
                    stop = RunStopped('MODEL_UNAVAILABLE', '模型服務暫時無法回應。',
                                      retryable=True, details=details)
            except timeout_errors:
                delay = 2 ** self.retries
                stop = RunStopped('MODEL_TIMEOUT', '模型請求逾時。', retryable=True)
            except conn_errors:
                delay = 2 ** self.retries
                stop = RunStopped('MODEL_UNAVAILABLE', '暫時無法連線至模型服務。', retryable=True)
            if self.retries >= MAX_RETRIES:
                raise stop
            if delay + .001 > self.remaining():
                raise timeout_stop()
            if self.rounds >= self.max_rounds:
                raise RunStopped('EXECUTION_LIMIT', '已達本輪模型呼叫上限。')
            self.retries += 1
            logger.info('agent_model_retry reason=%s delay_seconds=%s', stop.code, delay)
            time.sleep(delay)

    def model_attempt(self, request, model):
        started = time.monotonic()
        if self.request_id is not None:
            self.request_logger.info('llm_request_start request_id=%r model=%s attempt=%s',
                                     self.request_id, model, self.rounds)
        try:
            response = self.run(request)
        except Exception as exc:
            code = getattr(exc, 'code', None) or getattr(exc, 'status_code', None) or type(exc).__name__
            self.request_logger.info(
                'llm_request request_id=%r model=%s attempt=%s elapsed_ms=%d error=%s',
                self.request_id, model, self.rounds, (time.monotonic() - started) * 1000, code,
            )
            raise
        usage = getattr(response, 'usage_metadata', None) or getattr(response, 'usage', None)
        total_tokens = getattr(usage, 'total_token_count', None)
        if total_tokens is None:
            total_tokens = getattr(usage, 'total_tokens', None)
        thinking_tokens = getattr(usage, 'thoughts_token_count', None)
        self.request_logger.info(
            'llm_request request_id=%r model=%s attempt=%s elapsed_ms=%d total_tokens=%s thinking_tokens=%s',
            self.request_id, model, self.rounds, (time.monotonic() - started) * 1000,
            total_tokens, thinking_tokens,
        )
        return response