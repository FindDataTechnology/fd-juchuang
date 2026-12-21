"""数据库后端：共享 PostgreSQL 优先，未配置时显式回退本地 SQLite。

隔离约定（与全局迁移协调 README 一致）：同一套系统只保留一个 PG 实例，
本组件用 ``role=fd_juchuang`` / ``database=fd_juchuang`` / ``schema=public`` 做逻辑隔离，
不另起实例。

选择规则
--------
- 设了环境变量 ``FD_JUCHUANG_PG_URI``（非空）：连接共享 PG。
- 未设：回退到 ``FD_JUCHUANG_DB`` 指向的 SQLite 文件（缺省 ``~/.fd-juchuang/juchuang.db``），
  行为与改造前完全一致，本地开发/测试不被 PG 依赖绑死。

后端暴露的最小接口对齐 `sqlite3.Connection`：`execute / executescript /
executemany / commit / rollback / close / row_factory`；游标返回的行同时支持
下标（`row[0]`）与键名（`row["id"]`）以及 `keys()` / `dict(row)`。
"""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

#: PG 连接串环境变量名（缺省回退 SQLite）。
PG_URI_ENV = "FD_JUCHUANG_PG_URI"
#: SQLite 缺省文件（与各模块历史约定一致）。
DEFAULT_SQLITE_PATH = str(Path.home() / ".fd-juchuang" / "juchuang.db")


def pg_uri() -> str:
    """当前 PG 连接串（已 strip 空白）；未配置返回空串。"""
    return (os.environ.get(PG_URI_ENV) or "").strip()


def backend_name() -> str:
    """``postgresql`` 或 ``sqlite``（启动日志/排障用具名声明）。"""
    return "postgresql" if pg_uri() else "sqlite"


def is_pg() -> bool:
    return bool(pg_uri())


def default_sqlite_path() -> str:
    path = (os.environ.get("FD_JUCHUANG_DB") or "").strip()
    return path or DEFAULT_SQLITE_PATH


def table_exists(conn: Any, name: str) -> bool:
    """表是否存在（PG 用 `to_regclass`，SQLite 用 `sqlite_master`）。"""
    if is_pg():
        row = conn.execute(
            "SELECT to_regclass('public.' || %s) IS NOT NULL", (name,)
        ).fetchone()
        return bool(row[0])
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


# --------------------------------------------------------------------------- #
# PG 幂等 DDL（CREATE ... IF NOT EXISTS，可无限重放；schema=public）
# --------------------------------------------------------------------------- #

PG_SCHEMA_STATEMENTS: tuple[str, ...] = (
    # 剧本五表（projects / characters / scenes / lines / versions）
    """
    CREATE TABLE IF NOT EXISTS projects (
        id          BIGSERIAL PRIMARY KEY,
        user_id     TEXT NOT NULL,
        title       TEXT NOT NULL,
        logline     TEXT,
        created_at  TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_projects_user ON projects(user_id, created_at)",
    """
    CREATE TABLE IF NOT EXISTS characters (
        id          BIGSERIAL PRIMARY KEY,
        project_id  BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name        TEXT NOT NULL,
        appearance  TEXT NOT NULL,
        stance      TEXT,
        created_at  TEXT NOT NULL,
        asset_id    TEXT,
        asset_slug  TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_characters_project ON characters(project_id, created_at)",
    """
    CREATE TABLE IF NOT EXISTS scenes (
        id          BIGSERIAL PRIMARY KEY,
        project_id  BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        idx         INTEGER NOT NULL,
        title       TEXT NOT NULL,
        synopsis    TEXT,
        action      TEXT,
        transition  TEXT,
        conflict    TEXT,
        created_at  TEXT NOT NULL,
        asset_id    TEXT,
        asset_slug  TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_scenes_project ON scenes(project_id, idx)",
    """
    CREATE TABLE IF NOT EXISTS lines (
        id            BIGSERIAL PRIMARY KEY,
        scene_id      BIGINT NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
        idx           INTEGER NOT NULL,
        speaker_id    BIGINT NOT NULL REFERENCES characters(id),
        text          TEXT NOT NULL,
        parenthetical TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_lines_scene ON lines(scene_id, idx)",
    """
    CREATE TABLE IF NOT EXISTS versions (
        id          BIGSERIAL PRIMARY KEY,
        project_id  BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        snapshot    TEXT NOT NULL,
        created_at  TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_versions_project ON versions(project_id, created_at)",
    # 台账（facts / knowledge / foreshadow）+ 迁移账本
    """
    CREATE TABLE IF NOT EXISTS facts (
        id                  BIGSERIAL PRIMARY KEY,
        project_id          TEXT NOT NULL,
        subject             TEXT NOT NULL,
        predicate           TEXT NOT NULL,
        object              TEXT NOT NULL,
        valid_from_episode  INTEGER NOT NULL,
        valid_to_episode    INTEGER,
        created_at          TEXT NOT NULL,
        CHECK (valid_from_episode >= 1),
        CHECK (valid_to_episode IS NULL OR valid_to_episode >= valid_from_episode)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_facts_project_time ON facts(project_id, valid_from_episode, valid_to_episode)",
    """
    CREATE TABLE IF NOT EXISTS knowledge (
        id                  BIGSERIAL PRIMARY KEY,
        project_id          TEXT NOT NULL,
        character_id        TEXT NOT NULL,
        fact_reference      TEXT NOT NULL,
        learned_at_episode  INTEGER NOT NULL,
        source_scene_id     INTEGER,
        created_at          TEXT NOT NULL,
        CHECK (learned_at_episode >= 1)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_knowledge_character ON knowledge(project_id, character_id, learned_at_episode)",
    """
    CREATE TABLE IF NOT EXISTS foreshadow (
        id                          BIGSERIAL PRIMARY KEY,
        project_id                  TEXT NOT NULL,
        planted_in_episode          INTEGER NOT NULL,
        planned_resolution_episode  INTEGER,
        current_status              TEXT NOT NULL DEFAULT 'planted'
            CHECK (current_status IN ('planted','reinforced','resolved','abandoned')),
        resolution_episode          INTEGER,
        resolution_evidence         TEXT,
        hint_text                   TEXT NOT NULL,
        created_at                  TEXT NOT NULL,
        reinforced_count            INTEGER NOT NULL DEFAULT 0,
        last_reinforced_episode     INTEGER,
        updated_at                  TEXT,
        CHECK (planted_in_episode >= 1),
        CHECK (planned_resolution_episode IS NULL
               OR planned_resolution_episode >= planted_in_episode)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_foreshadow_project_status ON foreshadow(project_id, current_status, planned_resolution_episode)",
    """
    CREATE TABLE IF NOT EXISTS ledger_migrations (
        version    INTEGER PRIMARY KEY,
        name       TEXT NOT NULL,
        applied_at TEXT NOT NULL
    )
    """,
    # 审计 / 额度 / 内核态 / 分镜管线 / 质量
    """
    CREATE TABLE IF NOT EXISTS audit_log (
        id        TEXT PRIMARY KEY,
        user_id   TEXT,
        action    TEXT NOT NULL,
        resource  TEXT,
        outcome   TEXT NOT NULL,
        detail    TEXT,
        at        TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS gen_usage (
        id      BIGSERIAL PRIMARY KEY,
        user_id TEXT NOT NULL,
        kind    TEXT NOT NULL,
        units   INTEGER NOT NULL,
        at      TEXT NOT NULL DEFAULT now()::text
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_gen_usage_user ON gen_usage(user_id, kind, at)",
    """
    CREATE TABLE IF NOT EXISTS kernel_state (
        id          BIGSERIAL PRIMARY KEY,
        user_id     TEXT NOT NULL UNIQUE,
        mode        TEXT NOT NULL CHECK (mode IN ('linked', 'standalone')),
        cards_cache TEXT NOT NULL DEFAULT '{}',
        updated_at  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS storyboard (
        id          BIGSERIAL PRIMARY KEY,
        scene_id    BIGINT NOT NULL,
        idx         INTEGER NOT NULL,
        shot        TEXT NOT NULL,
        created_at  TEXT NOT NULL DEFAULT now()::text,
        UNIQUE (scene_id, idx)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shot_image (
        scene_id        BIGINT NOT NULL,
        shot_idx        INTEGER NOT NULL,
        asset_id        TEXT NOT NULL,
        slug            TEXT,
        idempotency_key TEXT NOT NULL,
        created_at      TEXT NOT NULL DEFAULT now()::text,
        PRIMARY KEY (scene_id, shot_idx)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS promptset (
        id             BIGSERIAL PRIMARY KEY,
        storyboard_id  BIGINT NOT NULL,
        form           TEXT NOT NULL,
        payload        TEXT NOT NULL,
        schema_version TEXT NOT NULL,
        created_at     TEXT NOT NULL DEFAULT now()::text,
        UNIQUE (storyboard_id, form)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS quality_migrations (
        version    INTEGER PRIMARY KEY,
        name       TEXT NOT NULL,
        applied_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS quality_assessments (
        id            BIGSERIAL PRIMARY KEY,
        project_id    TEXT NOT NULL,
        episode       INTEGER NOT NULL,
        episode_id    TEXT NOT NULL,
        overall_score DOUBLE PRECISION,
        blocked       INTEGER NOT NULL DEFAULT 0,
        redline_hit   INTEGER NOT NULL DEFAULT 0,
        payload       TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        CHECK (episode >= 1)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_quality_assessments_project ON quality_assessments(project_id, created_at)",
    """
    CREATE TABLE IF NOT EXISTS quality_policies (
        project_id  TEXT PRIMARY KEY,
        payload     TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    )
    """,
)


# --------------------------------------------------------------------------- #
# SQL 方言归一（SQLite 写法 → PG 可执行子集）
# --------------------------------------------------------------------------- #

_PRAGMA_RE = re.compile(r"^\s*PRAGMA\b", re.I)
_BEGIN_RE = re.compile(r"^\s*BEGIN\s+(IMMEDIATE|EXCLUSIVE|DEFERRED)?\s*$", re.I)
_COLLATE_RE = re.compile(r"\bCOLLATE\s+(NOCASE|BINARY)\b", re.I)
_INSERT_RE = re.compile(r"^\s*INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)", re.I)
_TABLE_NAME_RE = re.compile(r"(?:FROM|JOIN|INTO|UPDATE)\s+([A-Za-z_][A-Za-z0-9_]*)", re.I)


def _replace_placeholders(sql: str) -> str:
    """把语句里字符串字面量/标识符之外的 ``?`` 占位符换成 psycopg 的 ``%s``。"""
    out: list[str] = []
    i = 0
    n = len(sql)
    in_str = False
    in_ident = False
    while i < n:
        ch = sql[i]
        if in_str:
            out.append(ch)
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    out.append(sql[i + 1])
                    i += 2
                    continue
                in_str = False
            i += 1
            continue
        if in_ident:
            out.append(ch)
            if ch == '"':
                in_ident = False
            i += 1
            continue
        if ch == "'":
            in_str = True
            out.append(ch)
        elif ch == '"':
            in_ident = True
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _normalize(sql: str) -> str:
    """归一为 PG 可执行语句；PRAGMA 返回空串（调用方跳过）。"""
    if _PRAGMA_RE.match(sql):
        return ""
    s = _COLLATE_RE.sub("", sql)
    if _BEGIN_RE.match(s.strip()):
        return "BEGIN"
    return _replace_placeholders(s)


def _split_list(expr: str) -> list[str]:
    """按顶层逗号拆分列名/值列表（尊重单引号字符串与括号深度）。"""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_str = False
    for ch in expr:
        if ch == "'":
            in_str = not in_str
        if ch == "(" and not in_str:
            depth += 1
        if ch == ")" and not in_str:
            depth -= 1
        if ch == "," and depth == 0 and not in_str:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_script(sql: str) -> list[str]:
    """按分号切 DDL 脚本（仅用于 IF NOT EXISTS 幂等 DDL；不解析复杂 PL/pgSQL）。"""
    parts: list[str] = []
    buf: list[str] = []
    in_str = False
    for ch in sql:
        if ch == "'":
            in_str = not in_str
        if ch == ";" and not in_str:
            stmt = "".join(buf).strip()
            if stmt:
                parts.append(stmt)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


# --------------------------------------------------------------------------- #
# 行包装（同时支持下标与键名）
# --------------------------------------------------------------------------- #


class _Row(Mapping):
    """`sqlite3.Row` 最小替身：键名/下标访问 + `keys()` + Mapping 协议。"""

    def __init__(self, names: Sequence[str], values: Sequence[Any]) -> None:
        self._names = list(names)
        self._values = list(values)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return self._values[self._names.index(key)]
        return self._values[key]

    def __iter__(self):
        return iter(self._names)

    def __len__(self) -> int:
        return len(self._names)

    def keys(self) -> list[str]:
        return list(self._names)


class _EmptyCursor:
    lastrowid: Optional[int] = None
    rowcount = -1

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> list[Any]:
        return []


class _PgCursor:
    """PG 游标包装：暴露 lastrowid / fetchone / fetchall / keys。"""

    def __init__(self, cursor: Any, lastrowid: Optional[int]) -> None:
        self._cur = cursor
        self._names = [d[0] for d in (cursor.description or [])]
        self.lastrowid = lastrowid

    @property
    def rowcount(self) -> int:
        return int(self._cur.rowcount)

    def keys(self) -> list[str]:
        return list(self._names)

    def fetchone(self) -> Optional[_Row]:
        row = self._cur.fetchone()
        return None if row is None else _Row(self._names, row)

    def fetchall(self) -> list[_Row]:
        return [_Row(self._names, r) for r in self._cur.fetchall()]


class _PgConnection:
    """PG 连接包装，对齐本服务用到的 sqlite3.Connection 子集。"""

    backend = "postgresql"

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self._pk_cache: Optional[dict[str, str]] = None
        #: 兼容 sqlite3.Connection.row_factory 赋值（PG 行类型由包装层固定）。
        self.row_factory: Any = None

    # -- 目录缓存 ----------------------------------------------------------- #

    def _primary_keys(self) -> dict[str, str]:
        if self._pk_cache is not None:
            return self._pk_cache
        cur = self._conn.execute(
            """
            SELECT c.table_name, c.column_name
            FROM information_schema.table_constraints t
            JOIN information_schema.constraint_column_usage c
              ON c.constraint_name = t.constraint_name
             AND c.table_schema = t.table_schema
            WHERE t.constraint_type = 'PRIMARY KEY'
              AND c.table_schema = 'public'
            """
        )
        pks: dict[str, str] = {}
        for table, column in cur.fetchall():
            # 复合主键不做 lastrowid 回填（本服务主键均单列）。
            pks.setdefault(table, column)
        self._pk_cache = pks
        return pks

    # -- 语句执行 ----------------------------------------------------------- #

    def _rewrite_insert(self, norm: str) -> tuple[str, Optional[str]]:
        """自增主键列传 NULL 时去掉该列（PG serial 不替 NULL 取序列），并补 RETURNING。"""
        m = re.match(
            r"^(\s*INSERT\s+INTO\s+)([A-Za-z_][A-Za-z0-9_]*)\s*\((.*?)\)"
            r"\s*VALUES\s*\((.*?)\)(.*)$",
            norm, re.I | re.S,
        )
        if not m:
            return norm, None
        table = m.group(2)
        pk = self._primary_keys().get(table)
        if not pk:
            return norm, None
        cols = _split_list(m.group(3))
        vals = _split_list(m.group(4))
        rest = m.group(5)
        kept_cols: list[str] = []
        kept_vals: list[str] = []
        for col, val in zip(cols, vals):
            if col == pk and val.upper() == "NULL":
                continue  # 省略自增列 → 走序列默认值
            kept_cols.append(col)
            kept_vals.append(val)
        new_sql = (f"{m.group(1)}{table} ({', '.join(kept_cols)})"
                   f" VALUES ({', '.join(kept_vals)}){rest}")
        if not re.search(r"\bRETURNING\b", new_sql, re.I):
            new_sql = f"{new_sql.rstrip().rstrip(';')} RETURNING {pk}"
        return new_sql, pk

    def execute(self, sql: str, params: Optional[Sequence[Any]] = None) -> Any:
        norm = _normalize(sql)
        if not norm:
            return _EmptyCursor()
        if _BEGIN_RE.match(norm):
            # psycopg 非 autocommit 下首条语句已隐式开事务；重复显式 BEGIN 会报错，
            # 仅在连接空闲时发 BEGIN。
            if int(self._conn.info.transaction_status) == 0:
                self._conn.execute("BEGIN")
            return _EmptyCursor()
        pk: Optional[str] = None
        if _INSERT_RE.match(norm):
            norm, pk = self._rewrite_insert(norm)
        cur = self._conn.execute(norm, tuple(params) if params is not None else None)
        lastrowid: Any = None
        if pk is not None:
            row = cur.fetchone()
            lastrowid = row[0] if row else None
        return _PgCursor(cur, lastrowid)

    def executemany(self, sql: str, seq: Sequence[Sequence[Any]]) -> None:
        norm = _normalize(sql)
        if not norm:
            return
        self._conn.executemany(norm, [tuple(p) for p in seq])

    def executescript(self, sql: str) -> None:
        for stmt in _split_script(sql):
            norm = _normalize(stmt)
            if norm:
                self._conn.execute(norm)

    # -- 事务 / 生命周期 ---------------------------------------------------- #

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "_PgConnection":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


# --------------------------------------------------------------------------- #
# 连接工厂
# --------------------------------------------------------------------------- #


def connect(db_path: Optional[str] = None) -> Any:
    """打开数据库连接。

    PG 已配置时返回 PG 包装连接；否则返回原生 `sqlite3.Connection`（row_factory
    已设为 `sqlite3.Row`，与历史行为一致）。
    """
    uri = pg_uri()
    if uri:
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - 依赖缺失时响亮失败
            raise RuntimeError(
                "FD_JUCHUANG_PG_URI 已配置但缺少 psycopg 驱动；请在服务依赖中安装 "
                "psycopg[binary]。"
            ) from exc
        conn = psycopg.connect(uri, autocommit=False)
        pg = _PgConnection(conn)
        _ensure_pg_schema(pg)
        return pg

    path = db_path or default_sqlite_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def _ensure_pg_schema(pg: _PgConnection) -> None:
    """幂等建表/索引（PG 路径的 schema 落点；SQLite 路径走各模块自身迁移）。"""
    for stmt in PG_SCHEMA_STATEMENTS:
        pg.execute(stmt)
    pg.commit()
