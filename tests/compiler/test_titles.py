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


def test_display_title_replaces_underscores():
    from src.compiler.titles import display_title
    assert display_title("벡터_데이터베이스") == "벡터 데이터베이스"
    assert display_title("RAG") == "RAG"


@pytest.mark.parametrize("body, expected", [
    # 첫 줄 제목은 항상 표시 제목으로 맞춘다
    ("# 벡터_데이터베이스\n\n본문", "# 벡터 데이터베이스\n\n본문"),
    ("# 아무 제목\n본문", "# 벡터 데이터베이스\n본문"),
    # 첫 줄 제목이 없으면 붙인다
    ("본문만 있음", "# 벡터 데이터베이스\n\n본문만 있음"),
    ("## 색인\n\n본문", "# 벡터 데이터베이스\n\n## 색인\n\n본문"),
    # 제목과 같은 소제목은 지운다(밑줄·공백·대소문자 차이 무시)
    ("# 벡터_데이터베이스\n\n## 벡터 데이터베이스\n\n본문", "# 벡터 데이터베이스\n\n본문"),
    ("# x\n\n앞\n\n## 벡터_데이터베이스\n\n뒤\n\n## 색인\n\n끝", "# 벡터 데이터베이스\n\n앞\n\n뒤\n\n## 색인\n\n끝"),
    # 빈 본문은 그대로 둔다(철회 결과가 비었다는 뜻)
    ("", ""),
    ("  \n", "  \n"),
])
def test_normalize_headings(body, expected):
    from src.compiler.titles import normalize_headings
    assert normalize_headings("벡터_데이터베이스", body) == expected


def test_normalize_headings_is_idempotent():
    from src.compiler.titles import normalize_headings
    once = normalize_headings("청크_크기", "# 청크 크기\n\n작게\n\n## 청크 크기\n\n크게")
    assert once == "# 청크 크기\n\n작게\n\n크게"
    assert normalize_headings("청크_크기", once) == once


# ---- 링크 표현이 대상 문서의 이름과 이어지는지 ----

def test_label_names_title_accepts_title_substring_and_declared_alias() -> None:
    from src.compiler.titles import label_names_title

    rag_body = "# 검색 증강 생성\n\n검색 증강 생성(RAG, Retrieval-Augmented Generation)은 방식이다."
    assert label_names_title("임베딩", "임베딩", "")
    assert label_names_title("벡터_데이터베이스", "벡터 데이터베이스", "")
    assert label_names_title("청크_크기", "청크", "")                 # 표현이 제목에 들어 있다
    assert label_names_title("청킹", "청킹 방식", "")                 # 제목이 표현에 들어 있다
    assert label_names_title("검색_증강_생성", "RAG", rag_body)        # 제목 뒤 괄호의 별칭
    assert label_names_title("검색_증강_생성", "rag", rag_body)
    assert not label_names_title("검색_증강_생성", "RAG", "")          # 근거가 없으면 거부
    assert not label_names_title("LLM_위키_패턴", "언어 모델", "# LLM 위키 패턴\n\n언어 모델이 읽는다.")
    assert not label_names_title("청크_크기", "크", "")                # 한 글자는 우연으로 본다
    assert not label_names_title("청킹", "청크", "")


def test_rewrite_links_unlinks_what_keep_rejects() -> None:
    from src.compiler.titles import rewrite_links

    body, targets = rewrite_links(
        "[[B|언어 모델]]과 [[B]]와 [[C|별칭]]", ["B", "C"],
        keep=lambda title, label: not (title == "B" and label == "언어 모델"),
    )
    assert body == "언어 모델과 [[B]]와 [[C|별칭]]"
    assert targets == ["B", "C"]


def test_rewrite_links_leaves_code_alone() -> None:
    from src.compiler.titles import link_pairs, rewrite_links

    body = "본문 [[없는문서]]\n\n```bash\nif [[ -f file ]]; then\n```\n\n~~~\nm = [[0]]\n~~~\n\n인라인 `a[[1]]` 끝"
    out, targets = rewrite_links(body, ["B"], allowed=["B"])
    assert out == body.replace("[[없는문서]]", "없는문서")
    assert targets == []
    assert link_pairs(body, ["B"]) == {("없는문서", "없는문서")}


def test_label_names_title_accepts_alias_after_emphasised_title() -> None:
    from src.compiler.titles import label_names_title

    assert label_names_title("검색_증강_생성", "RAG", "**검색 증강 생성**(RAG)은 방식이다.")
    assert label_names_title("검색_증강_생성", "RAG", "`검색 증강 생성` (RAG, 알에이지)")


def test_normalize_headings_skips_tilde_fences() -> None:
    from src.compiler.titles import normalize_headings

    body = "# A\n\n~~~\n# A\n~~~"
    assert normalize_headings("A", body) == body


# ---- 알려진 한계 묶음: 낱말 단위 라벨 비교, 이미지 문법, 코드 울타리 ----

def test_label_names_title_compares_whole_words() -> None:
    from src.compiler.titles import label_names_title

    assert not label_names_title("RAID_구성", "AI", "")              # 낱말의 일부일 뿐이다
    assert not label_names_title("벡터_데이터베이스", "이터", "")
    assert label_names_title("청크_크기", "청크", "")
    assert label_names_title("청크_크기", "청크 크기를", "")           # 끝 낱말에 조사가 붙음
    assert label_names_title("RAG", "RAG 파이프라인", "")
    assert label_names_title("LLM_위키_패턴", "위키 패턴", "")
    assert label_names_title("벡터_데이터베이스", "벡터데이터베이스", "")  # 붙여 쓴 전체 제목


def test_image_embeds_are_not_links() -> None:
    from src.compiler.titles import link_pairs, rewrite_links

    body = "![[그림.png]] 와 ![[A]] 그리고 [[a]]"
    rewritten, targets = rewrite_links(body, ["A"], allowed=["A"])
    assert rewritten == "![[그림.png]] 와 ![[A]] 그리고 [[A|a]]" and targets == ["A"]
    assert link_pairs(body, ["A"]) == {("A", "a")}


def test_code_fences_follow_the_fence_length_and_inline_runs() -> None:
    from src.compiler.titles import rewrite_links

    def same(body: str) -> bool:
        return rewrite_links(body, ["A"], allowed=[]) == (body, [])

    assert same("````\n```\n[[a]]\n```\n[[a]]\n````")            # 네 개짜리 블록 안의 세 개짜리 줄
    assert same("~~~~\n~~~\n[[a]]\n~~~~")
    assert same("문장 ``코드 ` [[a]]`` 끝")                           # 백틱 두 개짜리 인라인 코드
    assert same("   ```\n[[a]]\n   ```")                            # 들여쓰기 세 칸까지
    # 줄 맨 앞의 인라인 코드는 블록의 시작이 아니다: 뒤의 링크는 링크로 다룬다.
    assert rewrite_links("```x``` 뒤의 [[a]]\n\n[[a]]", ["A"], allowed=[]) == ("```x``` 뒤의 a\n\na", [])
    # 닫는 줄이 더 짧으면 블록이 끝나지 않는다.
    assert same("````\n[[a]]\n```\n[[a]]")


def test_normalize_headings_respects_long_fences() -> None:
    from src.compiler.titles import normalize_headings

    body = "# X\n\n````\n```\n# X\n```\n# X\n````\n\n## X\n\n끝"
    assert normalize_headings("X", body) == "# X\n\n````\n```\n# X\n```\n# X\n````\n\n끝"


# ---- 알려진 한계 묶음의 검토 지적 ----

def test_indented_fences_inside_lists_are_code() -> None:
    from src.compiler.titles import normalize_headings, rewrite_links

    body = "1. 설치 확인\n\n    ```bash\n    set -e\n\n    if [[ -f x ]]; then echo ok; fi\n    ```\n"
    assert rewrite_links(body, [], allowed=[]) == (body, [])
    tilde = "- 항목\n\n        ~~~\n        m = [[1]]\n        ~~~"
    assert rewrite_links(tilde, [], allowed=[]) == (tilde, [])
    listed = "# X\n\n- a\n    ```bash\n# X\n    ```"
    assert normalize_headings("X", listed) == listed


def test_inline_code_does_not_cross_lines_and_embeds_need_a_leading_space() -> None:
    from src.compiler.titles import rewrite_links

    stray = "- the ` key\n- see [[Ghost]]\n- another ` here"
    assert rewrite_links(stray, [], allowed=[]) == ("- the ` key\n- see Ghost\n- another ` here", [])
    assert rewrite_links("정말 중요하다![[Ghost]]", [], allowed=[]) == ("정말 중요하다!Ghost", [])
    assert rewrite_links("그림: ![[a.png]]", [], allowed=[]) == ("그림: ![[a.png]]", [])


def test_label_names_title_tolerates_common_endings_and_punctuation() -> None:
    from src.compiler.titles import label_names_title

    for label in ["RAG에서는", "RAG란", "RAG처럼", "RAG와의", "RAG이다", "RAG,", "RAG(검색 증강 생성)", "RAGs"]:
        assert label_names_title("RAG", label, ""), label
    assert label_names_title("트랜스포머(기계학습)", "트랜스포머", "")
    assert label_names_title("임베딩", "임베딩(embedding)", "")
    assert not label_names_title("이", "이 문서", "")            # 한 글자 제목은 같을 때만
    assert not label_names_title("사", "사과", "")
    assert not label_names_title("RAG", "RAGTIME", "")
    assert not label_names_title("청킹", "청킹방식론", "")


# ---- 알려진 한계 묶음의 재검토 지적 ----

def test_label_names_title_handles_stacked_endings_joins_and_markup() -> None:
    from src.compiler.titles import label_names_title

    for label in ["모델에서도", "모델들이", "모델과는", "**모델**", "「모델」", "모델…", "모델·데이터", '"모델"', "모델."]:
        assert label_names_title("모델", label, ""), label
    assert label_names_title("RAG", "RAG에서의", "")
    assert label_names_title("GPT", "GPT-4", "") and label_names_title("GPT-4", "GPT", "")
    assert label_names_title("BERT", "BERT/GPT", "")
    assert label_names_title("C", "C 언어", "") and label_names_title("C", "C의", "")
    assert not label_names_title("이", "이 문서", "")
    assert not label_names_title("모델", "모델링", "")
    assert not label_names_title("메모", "메모리", "")
    assert not label_names_title("RAG", "RAGE", "")


def test_new_embeds_are_validated_and_known_embeds_are_left_alone() -> None:
    from src.compiler.titles import embed_targets, rewrite_links

    body = "그림 ![[그림.png]] 과 ![[Ghost]] 그리고 ![[real]]"
    assert embed_targets(body) == {"그림.png", "Ghost", "real"}
    assert embed_targets("`![[x]]` 와 글![[y]]") == set()
    assert rewrite_links(body, ["Real"], allowed=["Real"], embeds={"그림.png"}) == (
        "그림 ![[그림.png]] 과 !Ghost 그리고 ![[Real|real]]", ["Real"]
    )
    assert rewrite_links(body, ["Real"], allowed=["Real"]) == (body, [])   # 알려 주지 않으면 모두 그대로


def test_bang_after_inline_code_is_not_an_embed() -> None:
    from src.compiler.titles import rewrite_links

    assert rewrite_links("`x`![[Ghost]]", [], allowed=[]) == ("`x`!Ghost", [])


def test_indented_and_tabbed_fences_close() -> None:
    from src.compiler.titles import normalize_headings, rewrite_links

    body = "- 항목\n\n    ```\n    [[a]]\n    ```\n\n뒤의 [[Ghost]]"
    assert rewrite_links(body, [], allowed=[]) == (body.replace("[[Ghost]]", "Ghost"), [])
    tabbed = "- 항목\n\n\t```\n\t[[a]]\n\t```\n\n뒤의 [[Ghost]]"
    assert rewrite_links(tabbed, [], allowed=[]) == (tabbed.replace("[[Ghost]]", "Ghost"), [])
    assert normalize_headings("X", "# X\n\n    ```\n# X\n    ```\n\n## X\n\n끝") == "# X\n\n    ```\n# X\n    ```\n\n끝"


# ---- 네 커밋의 검토 지적 ----

def test_link_match_never_reaches_into_code() -> None:
    from src.compiler.titles import link_pairs, rewrite_links

    body = "bash 조건식은 [[ 로 시작한다.\n\n```bash\nif [[ -f x ]]; then echo; fi\n```"
    assert rewrite_links(body, [], allowed=[]) == (body, [])
    assert rewrite_links(body, []) == (body, [])
    inline = "여는 [[ 와 `a ]] b` 그리고 [[Ghost]]"
    assert rewrite_links(inline, [], allowed=[]) == ("여는 [[ 와 `a ]] b` 그리고 Ghost", [])
    assert link_pairs(body, []) == set()


def test_one_letter_latin_title_needs_its_own_word() -> None:
    from src.compiler.titles import label_names_title

    assert label_names_title("C", "C 언어", "") and label_names_title("C", "C의", "")
    assert label_names_title("C", "언어 C", "") and label_names_title("R", "R은", "")
    for title, label in [("C", "C-3PO"), ("C", "Cs"), ("A", "A/B 테스트"), ("X", "X-ray"),
                         ("a", "as"), ("I", "is"), ("e", "e-mail"), ("K", "K-팝")]:
        assert not label_names_title(title, label, ""), (title, label)


def test_replace_wikilinks_skips_empty_targets() -> None:
    from src.compiler.titles import replace_wikilinks

    assert replace_wikilinks("[[ ]] [[|x]] [[A|b]]", lambda t, l: f"<{t}:{l}>") == "[[ ]] [[|x]] <A:b>"
