"""범용 LLM 통신 래퍼 (위키 전용 프롬프트·스키마를 포함하지 않는다)."""
import json
import os
import re
from typing import Any

from openai import OpenAI

from src.compiler.settings import load_settings

_THINK_RE = re.compile(r"^\s*<think>.*?</think>", re.DOTALL)
_FENCE_RE = re.compile(r"^```[^\n]*\n(.*?)\n?```$", re.DOTALL)


class LLMResponseError(RuntimeError):
    """LLM 응답이 잘렸거나 비었거나 JSON 객체로 해석되지 않을 때 발생한다."""


class LLMClient:
    """OpenAI 호환 API(OpenAI, Gemini, Ollama)용 JSON 응답 래퍼."""

    def __init__(self, config_path: str = "config/settings.yaml") -> None:
        """설정을 읽고 SDK 클라이언트를 만든다.

        Args:
            config_path: 설정 YAML 경로.
        """
        self.config_path = config_path
        self.config: dict[str, Any] = load_settings(config_path)
        self.client: OpenAI = self._init_client()

    def _init_client(self) -> OpenAI:
        """설정에 맞는 OpenAI SDK 클라이언트를 만든다(SDK 재시도는 끈다).

        Returns:
            재시도 0회, 설정된 타임아웃을 가진 OpenAI 클라이언트.
        """
        provider = str(self.config.get("provider", "ollama")).lower()
        api_key = os.environ.get("OPENAI_API_KEY")
        base_url = os.environ.get("OPENAI_BASE_URL")
        if provider == "ollama":
            base_url = self.config.get("ollama_url")
            api_key = api_key or "ollama"
        kwargs: dict[str, Any] = {
            "api_key": api_key or "dummy-key-for-testing",
            "timeout": self.config["request_timeout_seconds"],
            "max_retries": 0,
        }
        if base_url:
            kwargs["base_url"] = base_url
        return OpenAI(**kwargs)

    def complete_json(self, system: str, user: str, schema: dict[str, Any], schema_name: str) -> dict[str, Any]:
        """프롬프트를 보내 JSON 객체 응답을 받아 파싱한다.

        Args:
            system: system 프롬프트.
            user: user 프롬프트.
            schema: 응답 JSON 스키마(structured_output이 json_schema일 때 사용).
            schema_name: 스키마 이름.

        Returns:
            파싱된 JSON 객체(dict).

        Raises:
            LLMResponseError: 응답이 잘렸거나, 비었거나, JSON 객체가 아닐 때.
        """
        kwargs: dict[str, Any] = {
            "model": self.config["model"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": self.config["temperature"],
        }
        mode = self.config.get("structured_output")
        if mode == "json_schema":
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema, "strict": True},
            }
        elif mode == "json_object":
            kwargs["response_format"] = {"type": "json_object"}
        if self.config.get("reasoning_effort") is not None:
            kwargs["reasoning_effort"] = self.config["reasoning_effort"]

        response = self.client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise LLMResponseError("LLM 응답이 길이 제한으로 잘렸습니다.")
        content = choice.message.content
        if not content:
            raise LLMResponseError("LLM 응답이 비어 있습니다.")

        text = _THINK_RE.sub("", content, count=1).strip()
        fenced = _FENCE_RE.match(text)
        if fenced:
            text = fenced.group(1).strip()
        try:
            result = json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMResponseError(f"LLM 응답을 JSON으로 해석할 수 없습니다: {e}") from e
        if not isinstance(result, dict):
            raise LLMResponseError("LLM 응답이 JSON 객체가 아닙니다.")
        return result
