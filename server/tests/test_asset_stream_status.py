"""资产取流路由 + i2v 状态路由（change deepen-video-creation-domain tasks 1.4 / 1.5）。

守三件：
1. `asset_download_url` 从 assets_get 取 download_url，按 owner 取、可回退服务身份；
2. `/asset/{id}/stream` 服务端取流并转发字节（浏览器不能直接嵌内部签名 URL）；
3. `/video/status/{job_id}` 归一化只读状态；不可用时 503 而非静默空成功。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fd_juchuang_api import vaas_client
from fd_juchuang_api.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FD_JUCHUANG_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("FD_JUCHUANG_AUTH_DEV_TOKENS", "tok=user_a")
    return TestClient(app, headers={"Authorization": "Bearer tok"})


def test_asset_download_url_reads_detail(monkeypatch):
    monkeypatch.setattr(vaas_client, "_call_tool",
                        lambda tool, args, timeout=0, user=None:
                        {"download_url": "http://v/download/abc"})
    assert vaas_client.asset_download_url("abc", user="u") == "http://v/download/abc"


def test_asset_download_url_none_when_missing(monkeypatch):
    monkeypatch.setattr(vaas_client, "_call_tool",
                        lambda *a, **k: {"asset": {}})
    assert vaas_client.asset_download_url("abc", user=None) is None


def test_stream_404_when_asset_unreadable(client, monkeypatch):
    monkeypatch.setattr(vaas_client, "asset_download_url", lambda aid, user=None: None)
    r = client.get("/api/v1/pipeline/asset/nope/stream")
    assert r.status_code == 404


def test_stream_proxies_bytes(client, monkeypatch):
    monkeypatch.setattr(vaas_client, "asset_download_url",
                        lambda aid, user=None: "http://v/download/abc")

    class _FakeResp:
        status_code = 200
        headers = {"content-type": "video/mp4"}

        def iter_bytes(self):
            yield b"hello-"
            yield b"world"

        def close(self):
            pass

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def build_request(self, *a, **k):
            return object()

        def send(self, req, stream=True):
            return _FakeResp()

        def close(self):
            pass

    import httpx
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    r = client.get("/api/v1/pipeline/asset/abc/stream")
    assert r.status_code == 200
    assert r.content == b"hello-world"
    assert r.headers["content-type"].startswith("video/mp4")


def test_video_status_normalized(client, monkeypatch):
    monkeypatch.setattr(vaas_client, "video_status",
                        lambda jid, user=None:
                        {"status": "succeeded", "asset_id": "a1", "file_path": "p.mp4"})
    r = client.get("/api/v1/pipeline/video/status/job123")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "succeeded"
    assert body["asset_id"] == "a1"
    assert body["file_paths"] == ["p.mp4"]


def test_video_status_unavailable_is_503(client, monkeypatch):
    def boom(jid, user=None):
        raise vaas_client.Unavailable("lane_down", "down")
    monkeypatch.setattr(vaas_client, "video_status", boom)
    r = client.get("/api/v1/pipeline/video/status/job123")
    assert r.status_code == 503
