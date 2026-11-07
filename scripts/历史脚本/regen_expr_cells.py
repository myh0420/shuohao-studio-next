# -*- coding: utf-8 -*-
"""精准重画受影响的表情格：
   - 全部角色：expr5(悲伤) / expr6(思索)  —— 拉开两者差异
   - 玄衡叟额外：expr4(愤怒)              —— 修掉此前「大笑」缺陷
   其余格不动；以 anchor.png 作 extra_body.image 参考图；跑完重建十视图。
"""
import os
import sys
import time
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_tenview_parts import build_tasks, ensure_anchor, run_task, parts_dir  # noqa: E402
from build_tenview import build  # noqa: E402
from tenview_spec import CHARACTERS  # noqa: E402

CAST_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast'

TARGETS = {
    '平安':     ['expr5.png', 'expr6.png'],
    '如意':     ['expr5.png', 'expr6.png'],
    '玄衡叟':   ['expr4.png', 'expr5.png', 'expr6.png'],
    '执法长老': ['expr5.png', 'expr6.png'],
    '死士首领': ['expr5.png', 'expr6.png'],
}


def main():
    t0 = time.time()
    total_ok = total_skip = total_fail = 0
    for char in CHARACTERS.keys():
        fnames = TARGETS.get(char, [])
        if not fnames:
            continue
        d = parts_dir(char)
        # 锚图（缺则生成），expr 格都以其为图生图参考
        anchor_path, _ = ensure_anchor(char, force=False)
        # 第 1 格平静 = 锚图，保持不动（不重画）

        tasks = [t for t in build_tasks(char) if t[1] in fnames]
        print(f'\n=== {char}  重画 {len(tasks)} 格 ===', flush=True)

        with ThreadPoolExecutor(max_workers=2) as ex:
            futs = {}
            for t in tasks:
                # run_task 第三参 force=True 才覆盖已存在文件
                futs[ex.submit(run_task, char, t, True, anchor_path)] = t
            done = 0
            for fu in as_completed(futs):
                kind, fname, status, path = fu.result()
                done += 1
                if status == 'ok':
                    total_ok += 1
                    print(f'  [{done}/{len(tasks)}] OK   {fname}', flush=True)
                elif status == 'skip':
                    total_skip += 1
                    print(f'  [{done}/{len(tasks)}] skip {fname}', flush=True)
                else:
                    total_fail += 1
                    print(f'  [{done}/{len(tasks)}] !!   {fname}  {status}', flush=True)

        # 重建该角色十视图（含终版 latest）
        out = os.path.join(CAST_DIR, char, 'default', f'ten-view.regen.png')
        missing = build(char, d, out)
        print(f'  -> 重建十视图: {"缺 "+",".join(missing) if missing else "16/16 OK"}', flush=True)

    print(f'\n完成  ok={total_ok} skip={total_skip} fail={total_fail}  用时 {time.time()-t0:.0f}s')


if __name__ == '__main__':
    main()
