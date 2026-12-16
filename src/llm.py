from __future__ import annotations

import json
import os
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI, APIConnectionError, APIStatusError, APITimeoutError


DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEEP_MODEL = "deepseek-reasoner"


class OpenAICompatibleClient:
    """Client for any OpenAI-compatible chat-completions endpoint.

    This covers local open-weight runtimes such as Ollama, vLLM and LM Studio
    as well as self-hosted gateways.  The application only depends on the
    small ``chat_json`` contract, so provider-specific SDKs stay optional.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str,
        base_url: str,
        timeout_seconds: int = 600,
        provider_name: str = "openai-compatible",
        extra_body: dict[str, Any] | None = None,
        max_retries: int | None = None,
        include_temperature: bool = True,
    ) -> None:
        key = api_key or "local"
        self.provider_name = provider_name
        self.model = model
        self.extra_body = dict(extra_body or {})
        self.include_temperature = include_temperature
        options = {"max_retries": max_retries} if max_retries is not None else {}
        self.client = OpenAI(api_key=key, base_url=base_url, timeout=timeout_seconds, **options)

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        json_mode: bool = False,
        temperature: float = 0.4,
    ) -> str:
        kwargs: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
        }
        if self.include_temperature:
            kwargs["temperature"] = temperature
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self.extra_body:
            kwargs["extra_body"] = self.extra_body

        try:
            response = self.client.chat.completions.create(**kwargs)
        except Exception as error:
            # Older local servers reject response_format even though they
            # support ordinary chat completions.  Retry once without that
            # optional hint; JSON is still validated below.
            if not (json_mode and "response_format" in kwargs and _is_response_format_error(error)):
                raise
            kwargs.pop("response_format", None)
            response = self.client.chat.completions.create(**kwargs)
        content = response.choices[0].message.content
        return content or ""

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        content = self.chat(
            messages,
            model=model,
            json_mode=True,
            temperature=temperature,
        )
        return _parse_json_response(content)


class AiServiceCallError(RuntimeError):
    """Allowlisted public errors; never retain provider bodies or request text."""

    MESSAGES = {
        "authentication_failed": "AI 服务认证失败，请在设置 → AI 服务中检查 API Key。",
        "permission_denied": "AI 服务拒绝访问，请检查该密钥的模型权限或服务商访问限制。",
        "insufficient_balance": "AI 服务余额不足，请在服务商处充值后重试。",
        "model_not_found": "AI 模型名称不存在或无权使用，请在设置 → AI 服务中填写服务商提供的 API 模型名称。",
        "endpoint_not_found": "AI 模型或接口地址不可用，请检查模型名称与 API 地址。",
        "invalid_request": "AI 服务不接受当前模型或请求参数，请检查 API 模型名称及接口兼容性。",
        "rate_limited": "AI 服务请求过于频繁或额度受限，请稍后重试并检查服务商额度。",
        "timeout": "AI 服务响应超时，请稍后重试。",
        "connection_failed": "无法连接 AI 服务，请检查网络及 API 地址。",
        "service_unavailable": "AI 服务暂时不可用，请稍后重试。",
        "invalid_response": "AI 服务未返回有效的 JSON 分析结果，请检查模型兼容性或稍后重试。",
        "key_unavailable": "已保存的 API Key 无法解密，请在设置 → AI 服务中重新填写。",
        "request_failed": "AI 服务调用未完成，请检查服务设置后重试。",
    }

    def __init__(self, code: str):
        self.code = code if code in self.MESSAGES else "request_failed"
        super().__init__(self.MESSAGES[self.code])


def _service_call_error(error: Exception) -> AiServiceCallError:
    if isinstance(error, APITimeoutError):
        return AiServiceCallError("timeout")
    if isinstance(error, APIConnectionError):
        return AiServiceCallError("connection_failed")
    if isinstance(error, APIStatusError):
        status = error.status_code
        # Inspect only known machine codes; never echo arbitrary upstream text.
        code = getattr(error, "code", None)
        if status in {400, 404, 422} and isinstance(code, str) and code.lower() in {
            "model_not_found", "invalid_model", "model_not_exist", "unknown_model"
        }:
            return AiServiceCallError("model_not_found")
        category = {400: "invalid_request", 401: "authentication_failed", 402: "insufficient_balance",
                    403: "permission_denied", 404: "endpoint_not_found", 422: "invalid_request",
                    429: "rate_limited"}.get(status)
        return AiServiceCallError(category or ("service_unavailable" if status >= 500 else "request_failed"))
    return AiServiceCallError("request_failed")


class SavedServiceClient(OpenAICompatibleClient):
    """Do not expose provider bodies/credentials through legacy error handlers."""
    def chat(self, *args, **kwargs):
        try:
            return super().chat(*args, **kwargs)
        except AiServiceCallError:
            raise
        except Exception as error:
            raise _service_call_error(error) from None

    def chat_json(self, *args, **kwargs):
        try:
            return super().chat_json(*args, **kwargs)
        except AiServiceCallError:
            raise
        except ValueError:
            raise AiServiceCallError("invalid_response") from None
        except Exception as error:
            raise _service_call_error(error) from None


class DeepSeekClient(OpenAICompatibleClient):
    """Backwards-compatible DeepSeek specialization."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        base_url: str = DEEPSEEK_BASE_URL,
    ) -> None:
        load_dotenv()
        key = api_key or os.getenv("DEEPSEEK_API_KEY")
        if not key:
            raise RuntimeError("缺少 DEEPSEEK_API_KEY。请复制 .env.example 为 .env 并填入 API key。")
        super().__init__(
            api_key=key,
            model=model,
            base_url=base_url,
            provider_name="deepseek",
        )


def _is_response_format_error(error: Exception) -> bool:
    text = str(error).lower()
    return "response_format" in text or "json_object" in text or "structured output" in text


def _parse_json_response(content: str) -> dict[str, Any]:
    cleaned = str(content or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for index, char in enumerate(cleaned):
            if char != "{":
                continue
            try:
                value, _ = decoder.raw_decode(cleaned[index:])
            except json.JSONDecodeError:
                continue
            break
        else:
            raise ValueError(f"模型没有返回合法 JSON：{cleaned[:500]}")
    if not isinstance(value, dict):
        raise ValueError(f"模型返回的 JSON 不是对象：{cleaned[:500]}")
    return value
