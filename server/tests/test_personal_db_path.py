"""审计库与业务库默认同库（personal docstring「同库共存」）。

未设 FD_JUCHUANG_DB 时，此前默认落到 ~/.juchuang/app.db，而 screenplay/ledger/
kernel/quality 全部默认 ~/.fd-juchuang/juchuang.db —— 本地/开发态审计与业务分家。
"""
from __future__ import annotations

import os

from fd_juchuang_api import personal


def test_default_db_matches_business_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FD_JUCHUANG_DB", raising=False)
    conn = personal.connect()
    conn.close()
    expected = tmp_path / ".fd-juchuang" / "juchuang.db"
    assert expected.exists()
    assert not (tmp_path / ".juchuang" / "app.db").exists()
