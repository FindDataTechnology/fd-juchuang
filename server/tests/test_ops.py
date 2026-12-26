"""`/api/v1/ops` 公开运行面读模型离线测试（SQLite 临时库，不联网）。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fd_juchuang_api import db, kernel, ledger, ops, personal, pipeline, quality, quota, screenplay


def _seed(tmp_path, monkeypatch):
    monkeypatch.delenv("FD_JUCHUANG_PG_URI", raising=False)
    monkeypatch.setenv("FD_JUCHUANG_DB", str(tmp_path / "ops-test.db"))
    monkeypatch.setenv("VAAS_MCP_URL", "http://vaas.invalid/mcp")
    monkeypatch.setenv("VAAS_SERVICE_TOKEN", "test-token")
    conn = db.connect()
    screenplay.migrate(conn)
    ledger.migrate(conn)
    pipeline.migrate(conn)
    quality.migrate(conn)
    personal.migrate(conn)
    kernel.migrate(conn)
    quota.ensure(conn)
    conn.execute(
        "INSERT INTO projects (id, user_id, title, logline, created_at) VALUES (1,'u1','t',NULL,'2026-01-01')"
    )
    conn.execute(
        "INSERT INTO characters (id, project_id, name, appearance, stance, created_at) VALUES (1,1,'甲','{}',NULL,'2026-01-01')"
    )
    conn.execute(
        "INSERT INTO scenes (id, project_id, idx, title, synopsis, created_at) VALUES (1,1,1,'第一场','', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO lines (scene_id, idx, speaker_id, text) VALUES (1,1,1,'台词')"
    )
    conn.execute(
        "INSERT INTO storyboard (scene_id, idx, shot) VALUES (1,1,'镜头')"
    )
    conn.execute(
        "INSERT INTO shot_image (scene_id, shot_idx, asset_id, idempotency_key) VALUES (1,1,'a1','k1')"
    )
    conn.execute(
        "INSERT INTO promptset (storyboard_id, form, payload, schema_version) VALUES (1,'image','{}','v1')"
    )
    conn.execute("INSERT INTO gen_usage (user_id, kind, units) VALUES ('u1','image',2)")
    conn.execute("INSERT INTO gen_usage (user_id, kind, units) VALUES ('u1','video',5)")
    conn.execute(
        "INSERT INTO audit_log (id, user_id, action, outcome, at) VALUES ('1','u1','auth','allowed','2026-01-01')"
    )
    conn.execute(
        "INSERT INTO audit_log (id, user_id, action, outcome, at) VALUES ('2','u1','auth','denied','2026-01-01')"
    )
    conn.execute(
        "INSERT INTO quality_assessments (project_id, episode, episode_id, overall_score, blocked, redline_hit, payload, created_at)"
        " VALUES ('1',1,'ep1',88.5,0,0,'{}','2026-01-01')"
    )
    conn.commit()
    conn.close()


def test_build_ops_aggregates_and_passes(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    payload = ops.build_ops()
    assert payload["schema"] == "solution-ops/v1"
    assert payload["domain"] == "video-creation"
    assert payload["available"] is True
    assert payload["evaluation"]["available"] is True
    assert payload["evaluation"]["status"] == "pass"
    checks = {c["id"]: c for c in payload["evaluation"]["checks"]}
    assert checks["storage_ready"]["ok"] is True
    assert checks["screenplay_chain"]["ok"] is True
    assert checks["storyboard_chain"]["ok"] is True
    assert checks["quality_rubric"]["ok"] is True
    assert checks["usage_metering"]["ok"] is True
    assert checks["audit_trail"]["ok"] is True
    metrics = {m["id"]: m for m in payload["metrics"]}
    assert metrics["projects_total"]["value"] == 1
    assert metrics["storyboards_total"]["value"] == 1
    assert metrics["shot_images_total"]["value"] == 1
    assert metrics["image_units_total"]["value"] == 2
    assert metrics["video_units_total"]["value"] == 5
    assert metrics["quality_assessments_total"]["value"] == 1
    assert metrics["quality_blocked_total"]["value"] == 0
    assert payload["monitoring"]["available"] is True
    assert payload["monitoring"]["usage"]["lines"] == 1


def test_ops_route_is_public(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    app = FastAPI()
    app.include_router(ops.router)
    res = TestClient(app).get("/api/v1/ops")
    assert res.status_code == 200
    body = res.json()
    assert body["schema"] == "solution-ops/v1"
    assert body["available"] is True
    assert body["evaluation"]["status"] == "pass"
