import os
from fastapi.testclient import TestClient
import pytest
from src.viewer.main import app

def test_root_index_html_load():
    # index.html이 존재하는지 검증하고 FastAPI가 정상적으로 읽어 오는지 확인
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    assert b"LLM Knowledge Wiki" in response.content
