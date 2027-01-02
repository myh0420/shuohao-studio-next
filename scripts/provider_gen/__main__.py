#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`python -m provider_gen image|video ...` 的入口（P188 拆包后补的）。

原文件结尾是 `if __name__ == "__main__": main()`。拆包后单文件已经不存在，
`python scripts/provider_gen.py` 这个用法一并消失，替换为：

    python scripts/provider_gen/__main__.py   # 等价于下面这条
    python -m provider_gen image --art ...     # 需要 scripts/ 在 sys.path（或用 cd scripts）

`__init__.py` 里已经补过 scripts/ 进 sys.path，所以从仓库根直接 `python -m` 也可用。
"""

from .cli import main

if __name__ == "__main__":
    main()
