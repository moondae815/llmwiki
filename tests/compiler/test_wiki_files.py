"""위키 파일 읽기·쓰기(프론트매터, 원자적 교체) 테스트."""
import os

import pytest

from src.compiler.wiki_files import (
    WikiFileError,
    body_fingerprint,
    build_frontmatter,
    read_wiki_file,
    write_wiki_file,
)


def test_roundtrip_with_hostile_summary(tmp_path):
    p = str(tmp_path / "A.md")
    summary = 'key: value\n"quoted" --- # not a comment'
    fm = build_frontmatter({}, "A", summary, ["a.txt", "sub/b.txt"], True, "사유: 둘이 다름")
    write_wiki_file(p, fm, "# A\n\n본문\n\n---\n\n구분선 아래")
    f = read_wiki_file(p)
    assert f.frontmatter == {"title": "A", "summary": summary, "sources": ["a.txt", "sub/b.txt"],
                             "conflict": True, "conflict_reason": "사유: 둘이 다름"}
    assert f.body == "# A\n\n본문\n\n---\n\n구분선 아래"


def test_user_keys_preserved_and_conflict_keys_dropped():
    existing = {"title": "old", "tags": ["x"], "conflict": True, "conflict_reason": "r", "aliases": ["에이"]}
    fm = build_frontmatter(existing, "A", "s", [], False, "")
    assert list(fm) == ["title", "summary", "sources", "tags", "aliases"]


def test_read_missing_returns_none(tmp_path):
    assert read_wiki_file(str(tmp_path / "none.md")) is None


def test_read_without_frontmatter_and_with_bom_crlf(tmp_path):
    p = tmp_path / "B.md"
    p.write_bytes("\ufeff# B\r\n\r\n본문\r\n".encode("utf-8"))
    f = read_wiki_file(str(p))
    assert f.frontmatter == {} and f.body == "# B\n\n본문"


def test_read_broken_frontmatter_falls_back(tmp_path):
    p = tmp_path / "C.md"
    p.write_text("---\ntitle: [unclosed\n---\n\n# C\n", encoding="utf-8")
    f = read_wiki_file(str(p))
    assert f.frontmatter == {} and f.body == "# C"
    assert f.frontmatter_error is True


@pytest.mark.parametrize("text", [
    "---\n{}\n---\n\n# E\n", "---\n---\n# E\n", "---\n\n  \n---\n# E\n", "# E\n", "---\ntitle: E\n---\n# E\n",
])
def test_valid_or_empty_frontmatter_is_not_an_error(tmp_path, text):
    p = tmp_path / "E.md"
    p.write_text(text, encoding="utf-8")
    f = read_wiki_file(str(p))
    assert f.frontmatter_error is False and f.body == "# E"


@pytest.mark.parametrize("text", ["---\n- a\n- b\n---\n# F\n", "---\ntitle: F\n# F\n"])
def test_non_mapping_or_unclosed_frontmatter_is_an_error(tmp_path, text):
    p = tmp_path / "F.md"
    p.write_text(text, encoding="utf-8")
    assert read_wiki_file(str(p)).frontmatter_error is True


def test_write_leaves_no_temp_files(tmp_path):
    write_wiki_file(str(tmp_path / "w" / "D.md"), {"title": "D"}, "# D")
    assert os.listdir(tmp_path / "w") == ["D.md"]


def test_read_non_utf8_raises_wiki_file_error(tmp_path):
    p = tmp_path / "Han.md"
    p.write_bytes("한글".encode("cp949"))
    with pytest.raises(WikiFileError, match="Han.md"):
        read_wiki_file(str(p))


@pytest.mark.skipif(os.name == "nt", reason="POSIX 권한 비트 전용")
def test_write_preserves_existing_mode(tmp_path):
    p = tmp_path / "E.md"
    p.write_text("old", encoding="utf-8")
    os.chmod(p, 0o640)
    write_wiki_file(str(p), {"title": "E"}, "# E")
    assert os.stat(p).st_mode & 0o777 == 0o640


@pytest.mark.skipif(os.name == "nt", reason="POSIX 권한 비트 전용")
def test_write_new_file_uses_umask_mode(tmp_path):
    ref = tmp_path / "ref.txt"
    with open(ref, "w") as f:
        f.write("x")
    write_wiki_file(str(tmp_path / "F.md"), {"title": "F"}, "# F")
    assert os.stat(tmp_path / "F.md").st_mode & 0o777 == os.stat(ref).st_mode & 0o777


# ---- 남겨 둔 파일의 머리말 정리 ----

def _raw(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def test_strip_compiler_keys_removes_only_compiler_keys_and_keeps_the_rest_byte_for_byte(tmp_path) -> None:
    from src.compiler.wiki_files import read_wiki_file, strip_compiler_keys

    path = tmp_path / "X.md"
    rest = "\r\n\r\n# X\r\n\r\n내 메모  \r\n\r\n---\r\n\r\n끝\r\n\r\n\r\n".encode("utf-8")
    head = ("---\r\ntitle: X\r\nsummary: 옛 요약이\r\n  두 줄이다\r\nsources:\r\n- a.txt\r\n"
            "conflict: true\r\nconflict_reason: 사유\r\ntags:\r\n- 내것\r\n---").encode("utf-8")
    path.write_bytes(b"\xef\xbb\xbf" + head + rest)
    assert strip_compiler_keys(str(path)) is True
    raw = _raw(path)
    assert raw.startswith(b"\xef\xbb\xbf---\r\n") and raw.endswith(b"---" + rest)
    assert b"\n" not in raw.replace(b"\r\n", b"")
    assert read_wiki_file(str(path)).frontmatter == {"title": "X", "tags": ["내것"]}
    assert strip_compiler_keys(str(path)) is False and _raw(path) == raw   # 더 걷어낼 것이 없다


@pytest.mark.parametrize("text", [
    "# X\n\n머리말 없음\n",
    "---\ntags: [내것, : bad\nsummary: 요약\n---\n\n# X\n",      # 해석할 수 없는 머리말
    "---\nsummary: 요약\n\n# 닫는 줄 없음\n",
    "---\ntitle: X\ntags: [a]\n---\n\n# X\n",                     # 컴파일러 항목이 제목뿐
])
def test_strip_compiler_keys_leaves_other_files_untouched(tmp_path, text) -> None:
    from src.compiler.wiki_files import strip_compiler_keys

    path = tmp_path / "X.md"
    path.write_bytes(text.encode("utf-8"))
    assert strip_compiler_keys(str(path)) is False and _raw(path) == text.encode("utf-8")
    assert strip_compiler_keys(str(tmp_path / "없음.md")) is False


def test_body_fingerprint_ignores_frontmatter_and_newline_style(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_bytes("---\ntitle: A\n---\n\n# A\n\n본문\n".encode())
    b.write_bytes("---\r\ntitle: A\r\nsummary: 다름\r\n---\r\n\r\n# A\r\n\r\n본문\r\n".encode())
    fa, fb = read_wiki_file(str(a)), read_wiki_file(str(b))
    assert body_fingerprint(fa.body) == body_fingerprint(fb.body)
    assert body_fingerprint(fa.body) != body_fingerprint(fa.body + "!")
    assert len(body_fingerprint("")) == 64
