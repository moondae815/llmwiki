"""컴파일러 설정 로더."""
import os
from typing import Any

import yaml

DEFAULT_SETTINGS: dict[str, Any] = {
    "provider": "ollama",
    "model": "llmwiki-qwen",
    "ollama_url": "http://localhost:11434/v1",
    "temperature": 0,
    "reasoning_effort": None,
    "structured_output": "json_schema",
    "max_input_chars": 80000,
    "max_documents_per_source": 8,
    "max_retries": 2,
    "request_timeout_seconds": 600,
}


def load_settings(config_path: str) -> dict[str, Any]:
    """기본 설정 위에 YAML 파일의 값을 덮어쓴 새 dict를 반환한다.

    Args:
        config_path: 설정 YAML 파일 경로. 파일이 없으면 기본값을 반환한다.

    Returns:
        병합된 설정 dict (DEFAULT_SETTINGS와 독립된 복사본).

    Raises:
        ValueError: YAML이 깨졌거나 최상위가 매핑이 아닐 때 (메시지에 경로 포함).
    """
    settings = dict(DEFAULT_SETTINGS)
    if not os.path.exists(config_path):
        return settings
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ValueError(f"설정 파일을 읽을 수 없습니다: {config_path} ({e})") from e
    if loaded is None:
        return settings
    if not isinstance(loaded, dict):
        raise ValueError(f"설정 파일의 최상위는 매핑이어야 합니다: {config_path}")
    settings.update(loaded)
    return settings
