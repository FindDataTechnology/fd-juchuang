"""`/usage` 须如实暴露 render 用量（此前 render 记账但读面不显示）。

渲染是本地零成本、只记归属（quota.cap('render')==0 不设闸），但既然写入了
gen_usage，读面就应可见——否则归因数据没有读者。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fd_juchuang_api import pipeline, quota
from fd_juchuang_api.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FD_JUCHUANG_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("FD_JUCHUANG_AUTH_DEV_TOKENS", "tok=user_a")
    monkeypatch.delenv("FD_JUCHUANG_QUOTA_IMAGE_CALLS", raising=False)
    monkeypatch.delenv("FD_JUCHUANG_QUOTA_VIDEO_SECONDS", raising=False)
    for k in ("VAAS_MCP_URL", "VAAS_SERVICE_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    return TestClient(app, headers={"Authorization": "Bearer tok"})


def test_usage_exposes_render(client):
    conn = pipeline.connect()
    try:
        quota.ensure(conn)
        quota.record(conn, "user_a", "render", 1)
        conn.commit()
    finally:
        conn.close()

    d = client.get("/api/v1/pipeline/usage").json()
    assert d["render"]["used"] == 1
    assert d["render"]["cap"] == 0


def test_upstream_non_object_payload_degrades(client, monkeypatch):
    """上游返回合法 JSON 但非对象（/usage/summary 空响应可为 []）时，
    只读透传不得 500——与 available=False 的其他失败路径同形，local 不受影响。"""
    from fd_juchuang_api import vaas_client

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"[]"

    monkeypatch.setattr(vaas_client, "_config", lambda: ("http://x/mcp", "tok"))
    monkeypatch.setattr(vaas_client.urllib.request, "urlopen", lambda *a, **k: _Resp())
    r = client.get("/api/v1/pipeline/usage")
    assert r.status_code == 200
    assert r.json()["upstream"] == {"available": False, "items": []}
