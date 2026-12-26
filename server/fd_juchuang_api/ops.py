"""公开运行面读模型：`/api/v1/ops`（FACET 领域方案的 evaluation / monitoring）。

为什么有它：FACET 的 `/api/solutions/video-creation/ops` 需要一份**真实可复核**的
上游读数，不能靠手写「已通过」。这里只做聚合读取：数据库里的项目/剧本/分镜/
生成用量/审计记录，加上确定性配置自检（质量 rubric 六维与红线规则），输出统一
`solution-ops/v1` 形状。不返回任何用户标识、标题、剧情正文或凭据。

无登录依赖：该读面只暴露聚合计数与能力自检结果，供公开方案详情页消费。
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from . import db, quality

router = APIRouter(prefix="/api/v1/ops", tags=["ops"])

#: 方案运行面必须存在的业务表（与 db.PG_SCHEMA_STATEMENTS 对齐；不含迁移账本）。
REQUIRED_TABLES: tuple[str, ...] = (
    "projects", "characters", "scenes", "lines", "versions",
    "facts", "knowledge", "foreshadow", "audit_log", "gen_usage",
    "storyboard", "shot_image", "promptset", "quality_assessments", "quality_policies",
)


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _scalar(conn: Any, sql: str) -> Any:
    row = conn.execute(sql).fetchone()
    return row[0] if row is not None else None


def _count(conn: Any, table: str) -> int:
    try:
        return int(_scalar(conn, f"SELECT COUNT(*) FROM {table}") or 0)
    except Exception:  # noqa: BLE001 -- 个别表缺失不应拖垮其余聚合
        return 0


def _usage_sum(conn: Any, kind: str) -> int:
    try:
        return int(_scalar(conn, f"SELECT COALESCE(SUM(units), 0) FROM gen_usage WHERE kind = '{kind}'") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _audit_counts(conn: Any) -> tuple[int, int]:
    try:
        rows = conn.execute(
            "SELECT outcome, COUNT(*) FROM audit_log WHERE action = 'auth' GROUP BY outcome"
        ).fetchall()
        out = {str(r[0]): int(r[1]) for r in rows}
        return out.get("allowed", 0), out.get("denied", 0)
    except Exception:  # noqa: BLE001
        return 0, 0


def _quality_counts(conn: Any) -> tuple[int, int, float]:
    """(评估次数, 阻断次数, 平均总分)。表空时返回 (0,0,0.0)。"""
    try:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(blocked), 0), COALESCE(AVG(overall_score), 0)"
            " FROM quality_assessments"
        ).fetchone()
        return int(row[0] or 0), int(row[1] or 0), float(row[2] or 0.0)
    except Exception:  # noqa: BLE001
        return 0, 0, 0.0


def _rubric_ready() -> tuple[bool, str]:
    dims = tuple(quality.DIMENSIONS)
    missing = [d for d in dims if not quality.RUBRIC.get(d)]
    red_lines = sum(1 for r in quality.RUBRIC.get("compliance", []) if getattr(r, "red_line", False))
    ok = len(dims) == 6 and not missing and red_lines > 0
    detail = f"六维 {len(dims) - len(missing)}/6 有规则；合规红线 {red_lines} 条"
    if missing:
        detail += f"；缺规则维度 {','.join(missing)}"
    return ok, detail


def _storage_ready(conn: Any) -> tuple[bool, str, int, int]:
    present = [t for t in REQUIRED_TABLES if db.table_exists(conn, t)]
    ok = len(present) == len(REQUIRED_TABLES)
    backend = db.backend_name()
    detail = f"{backend} · {len(present)}/{len(REQUIRED_TABLES)} 业务表可用"
    return ok, detail, len(present), len(REQUIRED_TABLES)


def build_ops(conn: Any = None) -> dict[str, Any]:
    """聚合出 solution-ops/v1。`conn` 可注入（测试）；缺省按 db.connect()。"""
    own = conn is None
    if own:
        conn = db.connect()
    try:
        storage_ok, storage_detail, tables_present, tables_total = _storage_ready(conn)
        projects = _count(conn, "projects")
        scenes = _count(conn, "scenes")
        lines = _count(conn, "lines")
        storyboards = _count(conn, "storyboard")
        shot_images = _count(conn, "shot_image")
        promptsets = _count(conn, "promptset")
        assessments, blocked, avg_score = _quality_counts(conn)
        image_units = _usage_sum(conn, "image")
        video_units = _usage_sum(conn, "video")
        allowed, denied = _audit_counts(conn)
        rubric_ok, rubric_detail = _rubric_ready()
    finally:
        if own:
            conn.close()

    screenplay_ok = projects >= 1 and scenes >= 1 and lines >= 1
    storyboard_ok = storyboards >= 1 and promptsets >= 1 and shot_images >= 1
    usage_ok = (image_units + video_units) > 0
    audit_ok = (allowed + denied) > 0
    vaas_ok = bool((os.environ.get("VAAS_MCP_URL") or "").strip()
                   and (os.environ.get("VAAS_SERVICE_TOKEN") or "").strip())

    checks = [
        {"id": "storage_ready", "label": "业务存储可用", "ok": storage_ok,
         "detail": storage_detail},
        {"id": "screenplay_chain", "label": "剧本到台词链路有真实数据", "ok": screenplay_ok,
         "detail": f"projects={projects} · scenes={scenes} · lines={lines}"},
        {"id": "storyboard_chain", "label": "分镜到提示集链路有真实数据", "ok": storyboard_ok,
         "detail": f"storyboard={storyboards} · promptset={promptsets} · shot_image={shot_images}"},
        {"id": "quality_rubric", "label": "六维质量 rubric 确定性自检", "ok": rubric_ok,
         "detail": rubric_detail},
        {"id": "usage_metering", "label": "生成用量计量有记录", "ok": usage_ok,
         "detail": f"image_units={image_units} · video_units={video_units}"},
        {"id": "audit_trail", "label": "鉴权审计有记录", "ok": audit_ok,
         "detail": f"allowed={allowed} · denied={denied}"},
        {"id": "vaas_configured", "label": "出图/改图供给方已配置", "ok": vaas_ok,
         "detail": "VAAS_MCP_URL 与 VAAS_SERVICE_TOKEN " + ("已注入" if vaas_ok else "未同时注入")},
    ]
    eval_ok = all(c["ok"] for c in checks)
    generated_at = _now_utc()

    denied_total = allowed + denied
    denied_ratio = round(denied / denied_total, 4) if denied_total else 0.0
    metrics = [
        {"id": "storage_tables", "label": "业务表可用", "value": f"{tables_present}/{tables_total}",
         "status": "pass" if storage_ok else "fail", "threshold": "全部业务表可用",
         "source": f"ops.storage（{db.backend_name()}）"},
        {"id": "projects_total", "label": "项目数", "value": projects, "status": "info",
         "threshold": "≥ 1", "source": "projects 聚合"},
        {"id": "scenes_total", "label": "场次数", "value": scenes, "status": "info",
         "threshold": "≥ 1", "source": "scenes 聚合"},
        {"id": "lines_total", "label": "台词数", "value": lines, "status": "info",
         "threshold": "≥ 1", "source": "lines 聚合"},
        {"id": "storyboards_total", "label": "分镜数", "value": storyboards, "status": "info",
         "threshold": "≥ 1", "source": "storyboard 聚合"},
        {"id": "shot_images_total", "label": "镜头图位数", "value": shot_images, "status": "info",
         "threshold": "≥ 1", "source": "shot_image 聚合"},
        {"id": "promptsets_total", "label": "提示集数", "value": promptsets, "status": "info",
         "threshold": "≥ 1", "source": "promptset 聚合"},
        {"id": "quality_assessments_total", "label": "质量评估次数", "value": assessments,
         "status": "info", "threshold": "≥ 1（历史评估；0 只表示尚未触发质量门）",
         "source": "quality_assessments 聚合"},
        {"id": "quality_blocked_total", "label": "质量门阻断次数", "value": blocked,
         "status": "info", "threshold": "记录性读数", "source": "quality_assessments 聚合"},
        {"id": "quality_avg_score", "label": "质量平均分", "value": round(avg_score, 2),
         "status": "info", "threshold": "仅在有评估记录时有意义",
         "source": "quality_assessments 聚合"},
        {"id": "image_units_total", "label": "出图用量（单位）", "value": image_units,
         "status": "info", "threshold": "记录性读数", "source": "gen_usage 聚合"},
        {"id": "video_units_total", "label": "视频用量（单位）", "value": video_units,
         "status": "info", "threshold": "记录性读数", "source": "gen_usage 聚合"},
        {"id": "auth_denied_ratio", "label": "鉴权拒绝占比", "value": denied_ratio,
         "status": "pass" if denied_ratio < 0.5 else "info",
         "threshold": "< 0.5（记录性，不作安全结论）", "source": "audit_log auth 聚合"},
    ]

    monitoring = {
        "available": bool(storage_ok),
        "status": "pass" if storage_ok else "fail",
        "generated_at": generated_at,
        "signals": [
            {"id": "storage", "ok": storage_ok, "detail": storage_detail},
            {"id": "rubric", "ok": rubric_ok, "detail": rubric_detail},
            {"id": "vaas", "ok": vaas_ok, "detail": "配置已注入" if vaas_ok else "配置未同时注入"},
        ],
        "usage": {
            "projects": projects,
            "scenes": scenes,
            "lines": lines,
            "storyboards": storyboards,
            "shot_images": shot_images,
            "promptsets": promptsets,
            "image_units": image_units,
            "video_units": video_units,
        },
    }

    return {
        "schema": "solution-ops/v1",
        "domain": "video-creation",
        "generated_at": generated_at,
        "available": True,
        "evaluation": {
            "available": True,
            "status": "pass" if eval_ok else "fail",
            "generated_at": generated_at,
            "checks": checks,
            "rerun": {
                "ops": "curl -s https://juchuang.finddatatech.cloud/api/v1/ops",
            },
        },
        "monitoring": monitoring,
        "metrics": metrics,
    }


@router.get("")
def ops() -> JSONResponse:
    try:
        return JSONResponse(build_ops())
    except Exception as exc:  # noqa: BLE001 -- 存储连不上要显式说不可用，不伪装成 0
        return JSONResponse(
            {
                "schema": "solution-ops/v1",
                "domain": "video-creation",
                "generated_at": _now_utc(),
                "available": False,
                "reason": f"ops_storage_unavailable: {type(exc).__name__}: {str(exc)[:160]}",
            },
            status_code=503,
        )
