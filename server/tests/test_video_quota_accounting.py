"""i2v 按秒计费的两条正确性契约。

1) 亚秒时长（duration_sec<1）int() 会变 0：既不预检额度、上游又按默认时长真付费
   生成、本地记 0 秒——额度旁路。每镜须至少请求并记 1 秒。
2) 显式 shot_idxs=[] 是「一镜都不选」，不是「全场」（省略才是全场）。否则会
   把整场所有镜都付费生成。
"""
from __future__ import annotations

import pytest

from fd_juchuang_api import pipeline, quota, vaas_client


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("FD_JUCHUANG_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("FD_JUCHUANG_QUOTA_VIDEO_SECONDS", raising=False)
    monkeypatch.setattr(vaas_client, "video_capabilities",
                        lambda: {"i2v": {"available": True, "first_frame_supported": True}})


def test_subsecond_shot_duration_is_not_zero(db, monkeypatch):
    shots = [{"idx": 0, "duration_sec": 0.5, "line": "风停了。"}]
    preview = pipeline._video_i2v(1, {}, shots, {0: "img-0"},
                                  pipeline.VideoRequest(route="i2v"), "user_a")
    assert preview["estimated_seconds"] >= 1

    got = []
    monkeypatch.setattr(vaas_client, "submit_video",
                        lambda **k: got.append(k) or {"job_id": "j-0"})
    pipeline._video_i2v(1, {}, shots, {0: "img-0"},
                        pipeline.VideoRequest(route="i2v", confirm=True), "user_a")
    assert got and got[0].get("duration", 0) >= 1
    conn = pipeline.connect()
    try:
        assert quota.used(conn, "user_a", "video") >= 1
    finally:
        conn.close()


def test_empty_shot_idxs_means_nothing_not_whole_scene(db, monkeypatch):
    shots = [{"idx": 0, "duration_sec": 3}, {"idx": 1, "duration_sec": 3}]
    calls = []
    monkeypatch.setattr(vaas_client, "submit_video",
                        lambda **k: calls.append(k) or {"job_id": "j"})
    out = pipeline._video_i2v(1, {}, shots, {},
                              pipeline.VideoRequest(route="i2v", confirm=True,
                                                    shot_idxs=[]), "user_a")
    assert calls == [], "空选择不得触发任何付费上游调用"
    assert out["requested"] == 0
    conn = pipeline.connect()
    try:
        assert quota.used(conn, "user_a", "video") == 0
    finally:
        conn.close()
