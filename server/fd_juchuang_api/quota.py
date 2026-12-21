"""每用户生成用量与额度闸（剧创按用户归属的"额度"落地）。

背景（change video-line-identity-and-metering）：生成面此前走单一服务身份
（`juchuang-service`），所有用户花同一份钱、无法按用户限额/归因。本模块把
"扣谁的额度、扣没扣、有没有超"在剧创侧落成真行为：

- 用量按 `user_id` 记入 `gen_usage` 表（与 pipeline 共库，幂等 DDL）；
- 生成/编辑/出片**发起前**按用户预检额度，超限直接 402 前置拒绝（不放行后追缴）；
- 成功后按用户记账（图=次，视频=秒；成片渲染本地 0 成本，只记归属不设闸）。

额度是每用户的**生成上限**，按滚动自然月（UTC）计：
  `FD_JUCHUANG_QUOTA_IMAGE_CALLS`  每用户每月出图次数上限（0/未设 = 不限）
  `FD_JUCHUANG_QUOTA_VIDEO_SECONDS` 每用户每月出片时长上限（0/未设 = 不限）

真金白银结算（sub2api 账户/充值/退款）是另一套系统，不在本模块——这里只保证
"额度按人头真实强制 + 用量可查可归因"，与资金通道解耦。
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

from fastapi import HTTPException

from . import db

_IMAGE, _VIDEO, _RENDER = "image", "video", "render"


def _uid(user_id) -> str:
    """FastAPI 注入时是 str；测试/直调时可能是 Depends 哨兵对象 → 归一。"""
    return user_id if isinstance(user_id, str) and user_id else "anonymous"


def cap(kind: str) -> int:
    """该类型的每用户每月上限；0 或未配置 = 不限。"""
    if kind == _IMAGE:
        return _env_int("FD_JUCHUANG_QUOTA_IMAGE_CALLS")
    if kind == _VIDEO:
        return _env_int("FD_JUCHUANG_QUOTA_VIDEO_SECONDS")
    return 0  # render：本地算力、零上游成本，不设闸


def _env_int(name: str) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
    except ValueError:
        # 配置错误不得静默变成「不限」——额度闸承诺按人头强制，坏值必须响亮失败。
        raise RuntimeError(f"{name} 不是整数：{raw!r}（只有 0/未设 才表示不限）")
    if value < 0:
        raise RuntimeError(f"{name} 不得为负：{value}")
    return value


def ensure(conn: sqlite3.Connection) -> None:
    if db.is_pg():  # PG schema 由 db._ensure_pg_schema 幂等建好
        return
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS gen_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            units INTEGER NOT NULL,
            at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_gen_usage_user ON gen_usage(user_id, kind, at);
        """
    )


def _month_prefix(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m")


def used(conn: sqlite3.Connection, user_id: str, kind: str,
         now: datetime | None = None) -> int:
    ensure(conn)
    user_id = _uid(user_id)
    row = conn.execute(
        "SELECT COALESCE(SUM(units),0) FROM gen_usage"
        " WHERE user_id=? AND kind=? AND substr(at,1,7)=?",
        (user_id, kind, _month_prefix(now)),
    ).fetchone()
    return int(row[0])


def check(conn: sqlite3.Connection, user_id: str, kind: str, need: int) -> None:
    """发起付费调用前的硬门：会超本用户本月额度则 402 拒绝（不发起任何调用）。"""
    user_id = _uid(user_id)
    limit = cap(kind)
    if limit <= 0 or need <= 0:
        return
    already = used(conn, user_id, kind)
    if already + need > limit:
        label = {_IMAGE: "出图次数", _VIDEO: "出片时长(秒)"}.get(kind, kind)
        raise HTTPException(
            status_code=402,
            detail={
                "message": f"本月{label}额度不足：已用 {already}/{limit}，本次需 {need}",
                "kind": kind, "used": already, "cap": limit, "need": need,
                "period": "month",
            },
        )


def record(conn: sqlite3.Connection, user_id: str, kind: str, units: int) -> None:
    """成功后按用户记账（不提交，由调用方统一 commit）。"""
    if units <= 0:
        return
    user_id = _uid(user_id)
    ensure(conn)
    conn.execute(
        "INSERT INTO gen_usage(user_id, kind, units) VALUES(?,?,?)",
        (user_id, kind, int(units)),
    )
