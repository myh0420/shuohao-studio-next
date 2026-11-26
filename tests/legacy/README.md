# tests/legacy —— 历史一次性脚本（不搬，仍留在 output/_tests）

边界约定：**项目级、需要长期回归的**测试 → 进 `tests/<分类>/`（入库、被 `run_all.py` 跑）。
**一次性排查 / 造数 / 探针** → 仍留在 `output/_tests/`（已被 `.gitignore` 忽略，不入库）。

为什么不做物理搬迁：`output/_tests/` 里 89 个条目是一个混合堆——`*_test.py`、fixture
子目录（`_zone_b_test/verify.py`）、运行日志、探针图片、临时 json。并且 `USAGE.md` /
`docs/TROUBLESHOOTING.md` 里有多处把它当「当时的验证证据」引用（记录历史），搬迁会让这些
引用集体失效，收益低而噪音大。

**新写的测试不要再放 `output/_tests/`**，一律进 `tests/<分类>/`。
如果某个历史脚本变成长跑的回归项，就把它按 `tests/` 的约定重写一份搬进来（用统一路径锚点、
退出码 0/1），原脚本留在原地当历史。
