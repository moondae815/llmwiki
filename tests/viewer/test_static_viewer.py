import os
import re
from fastapi.testclient import TestClient
import pytest
from src.viewer.main import app

def test_root_index_html_load():
    # index.html이 존재하는지 검증하고 FastAPI가 정상적으로 읽어 오는지 확인
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    assert b"LLM Knowledge Wiki" in response.content


def test_d3_served_locally_and_no_cdn_reference():
    """폐쇄망을 위해 D3가 로컬에서 제공되고 CDN 참조가 없어야 한다."""
    client = TestClient(app)
    r = client.get("/static/vendor/d3.v7.min.js")
    assert r.status_code == 200 and "d3js.org v7" in r.text[:200]
    html = client.get("/").text
    assert "/static/vendor/d3.v7.min.js" in html and "https://d3js.org" not in html


def test_viewer_references_no_external_urls():
    """폐쇄망을 위해 화면이 외부 URL(폰트 포함)을 일절 참조하지 않아야 한다."""
    html = TestClient(app).get("/").text
    assert re.search(r"""(?:src|href)\s*=\s*["']?\s*https?://""", html, re.IGNORECASE) is None
    assert re.search(r"""@import\s+url\(\s*["']?\s*http""", html, re.IGNORECASE) is None


def test_cross_conflict_banner_is_in_the_page_and_filled_as_text():
    html = TestClient(app).get("/").text
    assert 'id="cross-conflict-banner"' in html and 'id="cross-conflict-list"' in html
    assert "다른 문서와 내용이 어긋납니다" in html
    body = html[html.index("function renderCrossConflicts"):]
    body = body[:body.index("\n        }\n")]
    assert "textContent" in body and "innerHTML" not in body
    assert "renderCrossConflicts(doc.cross_conflicts" in html
