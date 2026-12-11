"""위키 파일 읽기·쓰기(프론트매터, 원자적 교체) 테스트."""
import os

import pytest

from src.compiler.wiki_files import (
    WikiFileError,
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
