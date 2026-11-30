"""按用户转发身份（X-Forwarded-User）的自检：VAAS 以该 sub 作 tenant owner。

VAAS hosted 的 current_owner() = X-Forwarded-User 的 sub（生成/用量/资产按此归属）。
剧创须把当前登录用户 sub 传过去，而不是固定服务身份。不依赖 pytest，可直接运行。
"""

import os

from fd_juchuang_api import vaas_client as v


def test_forwarded_user():
    os.environ.pop("VAAS_SERVICE_IDENTITY", None)
    assert v._forwarded_user("alice") == "alice"
    assert v._forwarded_user(None) == "juchuang-service"
    assert v._forwarded_user("") == "juchuang-service"
    os.environ["VAAS_SERVICE_IDENTITY"] = "svc-x"
    assert v._forwarded_user("alice") == "alice"
    assert v._forwarded_user(None) == "svc-x"


def test_generate_passes_user():
    cap = {}
    orig = v._call_tool

    def fake(tool, args, timeout=300.0, user=None):
        cap.update(tool=tool, user=user)
        return {"id": "x"}

    v._call_tool = fake
    try:
        v.generate_image("p", user="alice")
        v.edit_image("src", "inst", user="bob")
    finally:
        v._call_tool = orig
    assert cap["user"] == "bob"  # last call


def test_asset_fallback_to_service():
    calls = []

    def fake(tool, args, timeout=300.0, user=None):
        calls.append(user)
        return {"file_path": "/f.png"} if user is None else {}  # 用户查不到 → 服务身份命中

    orig = v._call_tool
    v._call_tool = fake
    try:
        p = v.asset_file_path("A", user="alice")
    finally:
        v._call_tool = orig
    assert p == "/f.png"
    assert calls == ["alice", None]


def teardown_module(module=None):
    os.environ.pop("VAAS_SERVICE_IDENTITY", None)


if __name__ == "__main__":
    fns = [x for k, x in sorted(globals().items()) if k.startswith("test_") and callable(x)]
    for fn in fns:
        fn(); print("ok", fn.__name__)
    teardown_module()
    print(f"PASS {len(fns)} checks")
