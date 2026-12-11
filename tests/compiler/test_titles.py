"""제목 정규화, 안전한 위키 경로, 위키링크 재작성 테스트."""
import os

import pytest

from src.compiler.titles import (
    InvalidTitleError,
    normalize_title,
    resolve_title,
    rewrite_links,
    wiki_path,
)


@pytest.mark.parametrize("raw,expected", [
    ("AI Agent", "AI_Agent"), ("  a \t b  ", "a_b"), ("../etc/passwd", "etcpasswd"),
    ("a<b>:c", "abc"), ("..hidden..", "hidden"), ("한글 제목", "한글_제목"), ("x" * 150, "x" * 100),
])
def test_normalize_title(raw, expected):
    assert normalize_title(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "///", "..", "INDEX", "index", "CON", "nul", "Com1"])
def test_normalize_title_rejects(raw):
    with pytest.raises(InvalidTitleError):
        normalize_title(raw)


def test_nfc_normalization():
    assert normalize_title("\u1100\u1161") == "\uac00"   # 분해형 "가" → 조합형


def test_resolve_title_prefers_existing_spelling():
    assert resolve_title("rag", ["RAG", "Other"]) == "RAG"
    assert resolve_title("New Doc", ["RAG"]) == "New_Doc"


def test_wiki_path_stays_inside(tmp_path):
    p = wiki_path(str(tmp_path), "AI_Agent")
    assert p == os.path.join(os.path.abspath(str(tmp_path)), "AI_Agent.md")
    with pytest.raises(InvalidTitleError):
        wiki_path(str(tmp_path), "../x")


def test_rewrite_links():
    body, targets = rewrite_links("see [[rag]] and [[Tool Use|도구]] and [[rag]] and [[///]]", ["RAG"])
    assert body == "see [[RAG|rag]] and [[Tool_Use|도구]] and [[RAG|rag]] and [[///]]"
    assert targets == ["RAG", "Tool_Use"]


def test_rewrite_links_case_variant_new_targets_resolve_to_first_spelling():
    body, targets = rewrite_links("[[New Doc]] 와 [[new doc]] 와 [[NEW_DOC|표시]]", [])
    assert targets == ["New_Doc"]
    assert body == "[[New_Doc|New Doc]] 와 [[New_Doc|new doc]] 와 [[New_Doc|표시]]"


def test_rewrite_links_leaves_matching_links_untouched():
    assert rewrite_links("[[RAG]] [[RAG|표시]]", ["RAG"]) == ("[[RAG]] [[RAG|표시]]", ["RAG"])


@pytest.mark.parametrize("raw", ["CON.txt", "nul.tar.gz", "Com1.md", "LPT9.x"])
def test_normalize_title_rejects_device_names_with_suffix(raw):
    with pytest.raises(InvalidTitleError):
        normalize_title(raw)


@pytest.mark.parametrize("raw,expected", [
    ("Node.js", "Node.js"), ("console", "console"), ("INDEX.notes", "INDEX.notes"),
])
def test_normalize_title_accepts_lookalikes(raw, expected):
    assert normalize_title(raw) == expected
