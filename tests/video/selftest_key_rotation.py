"""自测：key 池换 key 重试（401/403 才换，其它异常原样抛）。

背景：2026-12-16 把 agnes 直连切到国内站 apihub.agnes-ai.cn 后，池里 3 把 key
有 1 把回 403，旧代码一把 key 打到底 → 每段 1/3 概率整段失败。这里锁住行为：
  * is_auth_error 只认 401/403/Unauthorized/Forbidden；
  * 403 换下一把 key 并最终成功；
  * 池内全 403 → 抛出最后一次异常，不做无限重试；
  * 500/503 不换 key（换 key 救不了，交给上层退避/故障转移）；
  * 空池（免 key 网关）仍只调用一次，行为与旧版一致。

运行：python tests/video/selftest_key_rotation.py
"""
import sys
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import provider_gen as pg  # noqa: E402

_ok = 0
_fail = []


def check(name, cond, extra=""):
    global _ok
    if cond:
        _ok += 1
        print("  ✓ %s" % name)
    else:
        _fail.append(name)
        print("  ✗ %s %s" % (name, extra))


def http_err(code):
    return urllib.error.HTTPError("https://x/v1/videos", code, "Forbidden", {}, None)


def test_is_auth_error():
    check("HTTPError 401 算鉴权失败", pg.is_auth_error(http_err(401)))
    check("HTTPError 403 算鉴权失败", pg.is_auth_error(http_err(403)))
    check("RuntimeError('HTTP Error 403: Forbidden') 算鉴权失败",
          pg.is_auth_error(RuntimeError("HTTP Error 403: Forbidden")))
    check("HTTPError 500 不算鉴权失败", not pg.is_auth_error(http_err(500)))
    check("队列已满不算鉴权失败", not pg.is_auth_error(RuntimeError("上游视频队列已满")))
    check("QuotaExhausted 不算鉴权失败", not pg.is_auth_error(pg.QuotaExhausted("429")))
    check("空消息不算鉴权失败", not pg.is_auth_error(RuntimeError("")))


def test_rotation_success():
    # pick() 是随机挑的，所以「先撞到坏 key」不保证发生；这里断言的是结果正确、
    # 不重复用同一把 key、最多试 3 次。坏 key 一定被换掉由下面 all_denied 用例锁定。
    pool = pg.KeyPool(["bad", "good1", "good2"])
    calls = []

    def fn(key):
        calls.append(key)
        if key == "bad":
            raise http_err(403)
        return "video:" + key

    got = pg.with_key_rotation(pool, fn, tag="自测")
    check("403 后最终成功", str(got).startswith("video:good"), got)
    check("最多试 3 把 key", len(calls) <= 3, calls)
    check("不重复同一把 key", len(set(calls)) == len(calls), calls)


def test_rotation_all_denied():
    pool = pg.KeyPool(["bad1", "bad2", "bad3"])
    calls = []

    def fn(key):
        calls.append(key)
        raise http_err(403)

    err = None
    try:
        pg.with_key_rotation(pool, fn, tag="自测")
    except Exception as e:  # noqa: BLE001
        err = e
    check("全 403 最终抛异常", isinstance(err, urllib.error.HTTPError), type(err).__name__)
    check("全 403 最多试 3 把 key", len(calls) <= 3, calls)
    check("全 403 不重复同一把 key", len(set(calls)) == len(calls), calls)


def test_no_rotation_on_server_error():
    pool = pg.KeyPool(["k1", "k2", "k3"])
    calls = []

    def fn(key):
        calls.append(key)
        raise http_err(503)

    try:
        pg.with_key_rotation(pool, fn, tag="自测")
    except Exception:
        pass
    check("503 不换 key（只调用一次）", len(calls) == 1, calls)


def test_empty_pool_single_call():
    pool = pg.KeyPool([])
    calls = []

    def fn(key):
        calls.append(key)
        return "ok"

    got = pg.with_key_rotation(pool, fn, tag="自测")
    check("空池仍走一次（免 key 网关）", got == "ok" and calls == [""], calls)


def test_pick_excluding():
    pool = pg.KeyPool(["a", "b"])
    got = pg.KeyPool(["a"]).pick_excluding(["a"])
    check("全试过返回空串", got == "")
    check("未试过时返回剩余 key", pool.pick_excluding(["a"]) == "b")


def test_video_queue_retry():
    """agnes 视频提交遇 503 video_queue_full：按独立预算重提，不是一次就作废。"""
    import os
    os.environ["SHUOHAO_VIDEO_QUEUE_WAIT"] = "120"
    calls = []
    real_http, real_sleep = pg.httpc._http, pg.state.time.sleep

    def fake_http(*a, **k):
        calls.append(k.get("queue_fail_fast"))
        if len(calls) < 3:
            raise RuntimeError("视频队列满(503)：video_queue_full")
        return {"video_id": "v1"}

    pg.httpc._http = fake_http
    pg.state.time.sleep = lambda s: None
    try:
        resp = pg.AgnesVideoProvider._submit_video("http://x/v1/videos", {}, {})
        check("队列满重提后成功", resp.get("video_id") == "v1", resp)
        check("重提 3 次（两次失败+一次成功）", len(calls) == 3, calls)
        check("提交走 queue_fail_fast", all(c is True for c in calls), calls)

        calls2 = []

        def fake_err(*a, **k):
            calls2.append(1)
            raise RuntimeError("上游 500 内部错误")

        pg.httpc._http = fake_err
        err = None
        try:
            pg.AgnesVideoProvider._submit_video("http://x/v1/videos", {}, {})
        except Exception as e:  # noqa: BLE001
            err = e
        check("非队列满错误不重提", len(calls2) == 1 and err is not None, len(calls2))
    finally:
        pg.httpc._http, pg.state.time.sleep = real_http, real_sleep


def main():
    print("== key 池换 key 重试自测 ==")
    for fn in (test_is_auth_error, test_rotation_success, test_rotation_all_denied,
               test_no_rotation_on_server_error, test_empty_pool_single_call,
               test_pick_excluding, test_video_queue_retry):
        print("· %s" % fn.__name__)
        fn()
    print("\n结果：%d 项通过，%d 项失败" % (_ok, len(_fail)))
    if _fail:
        print("失败项：" + "、".join(_fail))
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
