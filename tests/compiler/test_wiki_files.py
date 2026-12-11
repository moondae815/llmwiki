"""위키 파일 읽기·쓰기(프론트매터, 원자적 교체) 테스트."""
import os

from src.compiler.wiki_files import build_frontmatter, read_wiki_file, write_wiki_file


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


def test_write_leaves_no_temp_files(tmp_path):
    write_wiki_file(str(tmp_path / "w" / "D.md"), {"title": "D"}, "# D")
    assert os.listdir(tmp_path / "w") == ["D.md"]
