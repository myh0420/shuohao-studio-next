# tests/skills —— 技能包自带自测（不搬文件）

`skills/<pkg>/scripts/selftest.mjs`、`test_*.py` 是**技能包自身的一部分**：技能会被单独
安装 / 分发，自测跟着包走才能保证装到别处也能自检。所以它们留在原位，不搬进 `tests/`。

统一跑法（会自动带上 `SHUOHAO_SKILLS_DIR`）：

```bash
python tests/run_all.py --only skills     # 只跑全部技能自测
python tests/run_all.py --only novel-script   # 只跑某个技能包
python tests/run_all.py --list            # 看完整清单
```

当前收录：

| 技能包 | 自测 |
|---|---|
| character-qc | `scripts/selftest.mjs` |
| character-refs | `scripts/selftest.mjs`、`test_prompt_budget.py`、`test_resolved_consistency.py` |
| novel-art | `scripts/selftest.mjs` |
| novel-characters | `scripts/selftest.mjs` |
| novel-outline | `scripts/selftest.mjs` |
| novel-script | `scripts/selftest.mjs` |
| novel-staging | `scripts/selftest.mjs` |
| novel-storyboard | `scripts/selftest.mjs` |
| shot-recipes | `scripts/selftest.mjs` |
| shuohao-report | `scripts/report-selftest.mjs` |

新增技能自测：直接放在该技能 `scripts/` 下，命名含 `selftest` 或以 `test_` 开头即会被发现。
