#!/usr/bin/env python3
"""按修复后的逻辑重切某 run 的分镜（⑦，仅分镜，不出视频），随后补渲染报告。

用途：限流解除后一键清掉「每个分镜 2–5 秒」历史告警（旧 board 全是 10 秒单切）。
注意：只重切分镜不会改变已有视频（frames/E0x/*.mp4 仍是旧 10 秒段），
若要让视频与重切后结构一致，请用前端「▶ 第N集」逐个重跑（会 ⑦+⑨+⑪）。

用法：
  python scripts/recut_storyboard.py output/run-1793875924
"""
import sys, os, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "webapp"))
import server  # noqa: E402


def main():
    run = sys.argv[1] if len(sys.argv) > 1 else "output/run-1793875924"
    out = Path(run).resolve()
    board = out / "storyboard" / "board.json"
    staging = out / "staging" / "staging.json"
    script = out / "script" / "script.json"
    outline = out / "outline" / "outline.json"
    cast = out / "characters" / "cast.json"
    art = out / "art" / "art.json"
    for f in (board, staging, script, outline, cast, art):
        if not f.exists():
            print("缺少:", f); sys.exit(1)

    cfg = server.load_config()
    llm = server._llm_spec()
    if not llm:
        print("未配置对话模型(llm_profile)，无法重切"); sys.exit(2)

    env = os.environ.copy()
    mk = server.get_master_key()
    if mk:
        env[server.MASTER_KEY_ENV] = mk
    p = server.effective_proxy(cfg)
    if p:
        env["HTTPS_PROXY"] = env["HTTP_PROXY"] = p

    steps = []
    def notify():
        pass

    t0 = time.time()
    # 先用 staging 刷新走位句，再按修复逻辑重切（单切锁 2–5 秒，段长=配置「每段时长」）
    server._refresh_board_blocking_from_staging(str(board), str(staging), str(script),
                                                str(outline), str(art), str(cast),
                                                env, steps, notify)
    seg = int(cfg.get("default_duration_seconds", 10) or 10)
    server._generate_storyboard_agnes(str(script), str(outline), str(cast), str(art),
                                     str(board), cfg, llm, steps, notify,
                                     seg_duration=seg, only_ep=None)
    # 补渲染全部报告
    server._render_run_reports(out, steps, tag="⑧报告·补渲染", env=env)
    print("重切完成，耗时 %.1fs；已补渲染报告。" % (time.time() - t0))
    print("复测质量门：")
    os.system('node skills/novel-storyboard/scripts/novel-storyboard.mjs checkup "%s" --script "%s"'
              % (board, script))


if __name__ == "__main__":
    main()
