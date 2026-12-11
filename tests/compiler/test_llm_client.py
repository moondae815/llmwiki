"""범용 LLM 래퍼(complete_json) 테스트. 네트워크 호출 없음."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.compiler.llm_client import LLMClient, LLMResponseError


def resp(content, finish_reason="stop"):
    return SimpleNamespace(choices=[SimpleNamespace(
        finish_reason=finish_reason, message=SimpleNamespace(content=content))])


@pytest.fixture
def client(tmp_path):
    return LLMClient(str(tmp_path / "none.yaml"))


@pytest.fixture
def create(client):
    client.client.chat.completions.create = MagicMock()
    return client.client.chat.completions.create


def test_json_schema_request_shape(client, create):
    create.return_value = resp('{"a": 1}')
    assert client.complete_json("S", "U", {"type": "object"}, "wiki_plan") == {"a": 1}
    kw = create.call_args.kwargs
    assert kw["response_format"] == {"type": "json_schema", "json_schema": {"name": "wiki_plan", "schema": {"type": "object"}, "strict": True}}
    assert kw["temperature"] == 0 and kw["model"] == "llmwiki-qwen" and "reasoning_effort" not in kw
    assert kw["messages"] == [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]


def test_json_object_mode_and_reasoning_effort(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text("structured_output: json_object\nreasoning_effort: none\n", encoding="utf-8")
    c = LLMClient(str(cfg))
    c.client.chat.completions.create = MagicMock(return_value=resp('{"a": 1}'))
    assert c.complete_json("S", "U", {"type": "object"}, "n") == {"a": 1}
    kw = c.client.chat.completions.create.call_args.kwargs
    assert kw["response_format"] == {"type": "json_object"} and kw["reasoning_effort"] == "none"


@pytest.mark.parametrize("content", ['```json\n{"a": 1}\n```', '```\n{"a": 1}\n```', '<think>음…</think>\n{"a": 1}', '  {"a": 1}  '])
def test_strips_fences_and_think(client, create, content):
    create.return_value = resp(content)
    assert client.complete_json("S", "U", {}, "n") == {"a": 1}


@pytest.mark.parametrize("r", [resp('{"a": 1', "stop"), resp('{"a": 1}', "length"), resp(None), resp(""), resp("[1, 2]")])
def test_bad_responses_raise(client, create, r):
    create.return_value = r
    with pytest.raises(LLMResponseError):
        client.complete_json("S", "U", {}, "n")


def test_ollama_provider_uses_ollama_url_without_sdk_retries(client):
    assert str(client.client.base_url).startswith("http://localhost:11434/v1") and client.client.max_retries == 0
