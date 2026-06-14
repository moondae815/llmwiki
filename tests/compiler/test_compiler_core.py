import os
import shutil
import unittest.mock as mock
import pytest
from src.compiler.database import WikiDatabase
from src.compiler.core import KnowledgeCompiler

@pytest.fixture
def setup_compiler():
    raw_dir = "tests/test_raw"
    wiki_dir = "tests/test_wiki"
    db_path = "tests/test_core.db"
    
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(wiki_dir, exist_ok=True)
    
    db = WikiDatabase(db_path)
    
    # Mock LLM Client
    mock_llm = mock.MagicMock()
    
    compiler = KnowledgeCompiler(raw_dir, wiki_dir, db, mock_llm)
    
    yield compiler, raw_dir, wiki_dir, db, mock_llm
    
    db.close()
    for path in [db_path, raw_dir, wiki_dir]:
        if os.path.exists(path):
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)

def test_compile_new_document(setup_compiler):
    compiler, raw_dir, wiki_dir, db, mock_llm = setup_compiler

    # 1. 새 파일 작성
    source_path = os.path.join(raw_dir, "ai_agent.txt")
    with open(source_path, "w", encoding="utf-8") as f:
        f.write("An AI Agent is a system that can plan and use tools.")

    # 2. LLM Mock 응답 정의
    mock_llm.generate_compilation.return_value = {
        "action": "CREATE_NEW",
        "target_document": "AI_Agent",
        "content_to_insert": "# AI Agent\n\nAI Agent is an autonomous system.",
        "summary": "AI Agent의 동작 원리와 도구 사용을 설명함.",
        "wiki_links": ["RAG", "Tool_Use"],
        "conflict_detected": False,
        "conflict_reason": ""
    }

    # 3. 컴파일러 실행
    compiler.compile_file(source_path)

    # 4. 검증: 위키 파일이 생성되었는가?
    target_wiki_path = os.path.join(wiki_dir, "AI_Agent.md")
    assert os.path.exists(target_wiki_path)
    with open(target_wiki_path, "r", encoding="utf-8") as f:
        content = f.read()
        assert "title: AI_Agent" in content
        assert "AI Agent is an autonomous system." in content

    # 5. 검증: DB에 메타데이터와 링크가 저장되었는가?
    cursor = db.conn.cursor()
    cursor.execute("SELECT * FROM documents WHERE title='AI_Agent'")
    doc = cursor.fetchone()
    assert doc is not None
    assert doc["has_conflict"] == 0
    assert doc["summary"] == "AI Agent의 동작 원리와 도구 사용을 설명함."

    # 미존재 링크에 대한 임시 문서가 선제 등록되었는지 검사
    cursor.execute("SELECT * FROM documents WHERE title='Tool_Use'")
    tool_doc = cursor.fetchone()
    assert tool_doc is not None
    assert tool_doc["summary"] == "임시 지식"

    # INDEX.md가 자동 생성되고 임시 지식이 제외되었는지 검사
    index_path = os.path.join(wiki_dir, "INDEX.md")
    assert os.path.exists(index_path)
    with open(index_path, "r", encoding="utf-8") as f:
        index_content = f.read()
        # 포맷 검증
        assert "- [[AI_Agent]] : AI Agent의 동작 원리와 도구 사용을 설명함." in index_content
        # 임시 지식은 제외(Filtering) 검증
        assert "Tool_Use" not in index_content

    # 가상의 RAG 문서 정보 추가 후 링크 검증
    # (이미 compile_file 내에서 RAG에 대한 임시 지식이 들어갔으나, upsert하여 실제 지식으로 만듦)
    rag_id = db.upsert_document("RAG", "wiki/RAG.md", "RAG 본문", 0, "RAG 요약", 0)
    doc_id = doc["id"]
    
    # 컴파일러가 추출한 links 테이블 검토
    compiler.process_extracted_links(doc_id, ["RAG", "Tool_Use"])
    backlinks = db.get_backlinks(rag_id)
    assert len(backlinks) == 1
    assert backlinks[0]["title"] == "AI_Agent"


def test_compile_conflict_and_update(setup_compiler):
    compiler, raw_dir, wiki_dir, db, mock_llm = setup_compiler

    # 1. 기존 문서 생성
    source_path = os.path.join(raw_dir, "conflict_doc.txt")
    with open(source_path, "w", encoding="utf-8") as f:
        f.write("Original text.")

    # 2. 첫 컴파일 (CREATE_NEW)
    mock_llm.generate_compilation.return_value = {
        "action": "CREATE_NEW",
        "target_document": "Conflict_Doc",
        "content_to_insert": "# Conflict Doc\n\nOriginal wiki content.",
        "summary": "최초 작성",
        "wiki_links": [],
        "conflict_detected": False,
        "conflict_reason": ""
    }
    compiler.compile_file(source_path)

    # 3. 충돌 감지 및 업데이트 시나리오 (UPDATE)
    mock_llm.generate_compilation.return_value = {
        "action": "UPDATE",
        "target_document": "Conflict_Doc",
        "content_to_insert": "New content that conflicts.",
        "summary": "충돌 정보 업데이트",
        "wiki_links": [],
        "conflict_detected": True,
        "conflict_reason": "기존 지식과 상반되는 주장 발견"
    }
    compiler.compile_file(source_path)

    # 4. 검증: 파일 업데이트 및 충돌 마킹 확인
    target_wiki_path = os.path.join(wiki_dir, "Conflict_Doc.md")
    assert os.path.exists(target_wiki_path)
    with open(target_wiki_path, "r", encoding="utf-8") as f:
        file_content = f.read()
        
        # Frontmatter 검증
        assert "conflict: true" in file_content
        # 본문 최상단 warning 배너 검증
        assert "> [!WARNING]" in file_content
        assert "지식 충돌이 감지되었습니다. 사유: 기존 지식과 상반되는 주장 발견" in file_content
        # 기존 텍스트에 덧붙여졌는지(Append) 검증
        assert "Original wiki content." in file_content
        assert "New content that conflicts." in file_content

    # DB 필드 검증
    cursor = db.conn.cursor()
    cursor.execute("SELECT * FROM documents WHERE title='Conflict_Doc'")
    doc = cursor.fetchone()
    assert doc is not None
    assert doc["has_conflict"] == 1
    assert doc["summary"] == "충돌 정보 업데이트"


def test_compile_file_llm_exception(setup_compiler):
    compiler, raw_dir, wiki_dir, db, mock_llm = setup_compiler

    # 1. 새 파일 작성
    source_path = os.path.join(raw_dir, "exception_doc.txt")
    with open(source_path, "w", encoding="utf-8") as f:
        f.write("Some content.")

    # 2. LLM Client에서 예외가 발생하도록 설정
    mock_llm.generate_compilation.side_effect = Exception("LLM connection timed out")

    # 3. 컴파일러 실행 (예외가 발생하더라도 크래시 없이 안전하게 리턴되어야 함)
    try:
        compiler.compile_file(source_path)
    except Exception as e:
        pytest.fail(f"compile_file raised an exception: {e}")

    # 4. 검증: 위키 파일이 생성되지 않았어야 함
    target_wiki_path = os.path.join(wiki_dir, "exception_doc.md")
    assert not os.path.exists(target_wiki_path)

    # 5. DB에도 저장되지 않았어야 함
    cursor = db.conn.cursor()
    cursor.execute("SELECT * FROM documents WHERE title='exception_doc'")
    assert cursor.fetchone() is None
