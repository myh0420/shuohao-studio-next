# -*- coding: utf-8 -*-
"""单独重试失败的单格：如意 expr6（SSL 握手超时导致上一轮 FAIL）。"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_tenview_parts import build_tasks, ensure_anchor, run_task, parts_dir  # noqa: E402
from build_tenview import build  # noqa: E402

CAST_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast'
CHAR = '如意'
FNAMES = ['expr6.png']


def main():
    t0 = time.time()
    d = parts_dir(CHAR)
    anchor_path, _ = ensure_anchor(CHAR, force=False)
    tasks = [t for t in build_tasks(CHAR) if t[1] in FNAMES]
    print(f'=== {CHAR} 重试 {len(tasks)} 格 ===', flush=True)
    with ThreadPoolExecutor(max_workers=1) as ex:
        futs = {ex.submit(run_task, CHAR, t, True, anchor_path): t for t in tasks}
        for fu in as_completed(futs):
            kind, fname, status, path = fu.result()
            print(f'  {fname}: {status}', flush=True)
    out = os.path.join(CAST_DIR, CHAR, 'default', f'ten-view.regen.png')
    missing = build(CHAR, d, out)
    print(f'  -> 重建十视图: {"缺 " + ",".join(missing) if missing else "16/16 OK"}  用时 {time.time()-t0:.0f}s')


if __name__ == '__main__':
    main()
