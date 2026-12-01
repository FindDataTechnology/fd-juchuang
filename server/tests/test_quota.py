"""每用户生成额度/用量闸的自检（change video-line-identity-and-metering）。

不依赖 pytest：`python tests/test_quota.py` 直接跑（CI 里 pytest 也可收集这些 test_* 函数）。
用环境变量控制额度，断言"超限 402、按用户隔离、记账累加、非 str 身份归一"。
"""

import os
import sqlite3

from fd_juchuang_api import quota

_KEYS = ("FD_JUCHUANG_QUOTA_IMAGE_CALLS", "FD_JUCHUANG_QUOTA_VIDEO_SECONDS")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    quota.ensure(c)
    return c


def _set(**env):
    for k in _KEYS:
        os.environ.pop(k, None)
    for k, v in env.items():
        os.environ[k] = str(v)


def _raises_402(fn) -> bool:
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return getattr(e, "status_code", None) == 402
    return False


def test_unlimited_when_unset():
    _set()
    quota.check(_conn(), "u", "image", 10_000)  # 不抛


def test_invalid_cap_env_fails_loud_not_unlimited():
    # 坏值（非整数 / 负数）不得静默变成「不限」，否则额度闸被整体绕过。
    for bad in ("5x", "-3"):
        _set(FD_JUCHUANG_QUOTA_IMAGE_CALLS=bad)
        try:
            quota.cap("image")
        except RuntimeError:
            pass
        else:
            raise AssertionError(f"malformed quota env {bad!r} became unlimited")


def test_over_cap_raises_402():
    _set(FD_JUCHUANG_QUOTA_IMAGE_CALLS=5)
    c = _conn()
    quota.record(c, "u", "image", 4)
    quota.check(c, "u", "image", 1)  # 4+1<=5 ok
    assert _raises_402(lambda: quota.check(c, "u", "image", 2))  # 4+2>5


def test_record_accumulates():
    _set(FD_JUCHUANG_QUOTA_IMAGE_CALLS=10)
    c = _conn()
    quota.record(c, "u", "image", 3)
    quota.record(c, "u", "image", 2)
    assert quota.used(c, "u", "image") == 5


def test_per_user_isolated():
    _set(FD_JUCHUANG_QUOTA_IMAGE_CALLS=5)
    c = _conn()
    quota.record(c, "a", "image", 5)
    quota.check(c, "b", "image", 5)  # b 不受 a 影响
    assert _raises_402(lambda: quota.check(c, "a", "image", 1))


def test_video_seconds():
    _set(FD_JUCHUANG_QUOTA_VIDEO_SECONDS=10)
    c = _conn()
    quota.record(c, "u", "video", 6)
    assert _raises_402(lambda: quota.check(c, "u", "video", 5))


def test_render_never_gated():
    _set()
    quota.check(_conn(), "u", "render", 10_000)


def test_depends_sentinel_coerced():
    _set(FD_JUCHUANG_QUOTA_IMAGE_CALLS=1)
    c = _conn()
    quota.record(c, object(), "image", 1)  # 非 str 身份 → 归一 anonymous，不崩
    assert quota.used(c, "anonymous", "image") == 1


def teardown_module(module=None):  # pytest 自动调用；standalone 在 __main__ 调
    for k in _KEYS:
        os.environ.pop(k, None)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    teardown_module()
    print(f"PASS {len(fns)} checks")
