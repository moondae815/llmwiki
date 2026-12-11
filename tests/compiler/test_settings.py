"""설정 로더 테스트."""
import pytest

from src.compiler.settings import DEFAULT_SETTINGS, load_settings


def test_missing_file_returns_defaults(tmp_path):
    s = load_settings(str(tmp_path / "none.yaml"))
    assert s["provider"] == "ollama" and s["max_input_chars"] == 80000
    assert s["max_documents_per_source"] == 8 and s["max_retries"] == 2
    assert s["reasoning_effort"] is None and s["structured_output"] == "json_schema"


def test_file_overrides_only_given_keys(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("model: other\nmax_retries: 5\n", encoding="utf-8")
    s = load_settings(str(p))
    assert s["model"] == "other" and s["max_retries"] == 5 and s["temperature"] == 0


def test_broken_yaml_raises_value_error(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("model: [unclosed", encoding="utf-8")
    with pytest.raises(ValueError, match="s.yaml"):
        load_settings(str(p))


def test_load_does_not_mutate_defaults(tmp_path):
    load_settings(str(tmp_path / "none.yaml"))["model"] = "x"
    assert DEFAULT_SETTINGS["model"] == "llmwiki-qwen"
