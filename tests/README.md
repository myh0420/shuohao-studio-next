# tests/ —— 本项目全部测试的集中地

所有**项目级**测试都在这里，按流水线步骤分门别类。技能包自带的自测仍留在各技能内
（见下方「为什么不搬技能自测」），由本目录的统一入口一并调用。

## 一键跑

```bash
python tests/run_all.py                  # 全跑（80 项，约 1.6 分钟）
python tests/run_all.py --only video     # 只跑一类（可逗号分隔：video,image）
python tests/run_all.py --list           # 只看清单
python tests/run_all.py --skip-skills    # 跳过 skills/ 内自测
python tests/run_all.py -q               # 安静模式（只打失败明细 + 汇总）
python tests/run_all.py --timeout 900    # 单个测试超时秒数（默认 600）
```

退出码：`0` 全通过；`1` 有失败。每个测试都是独立子进程，互不污染。

## 目录

| 目录 | 覆盖 | 对应流水线步骤 |
|---|---|---|
| `pipeline/` | 步骤顺序、前后端顺序一致性 | ①–⑫ 编排 |
| `script/` | 剧本告警、时长闭环、台词切分、未定义变量、坏 JSON 抢救 | ⑤剧本 / ⑦分镜 |
| `stage/` | 站位报告的展示 / 可操作 / 写回链路 | ⑥站位 |
| `image/` | 图片异步兜底、参考图预算、重出缓存、角色描述双路线、关键帧按内容跳过 | ③圣经卡 / ④美术 / ⑧关键帧 |
| `video/` | 视频异步回调、端到端、P1 三开关、协议族、冷却重试、走位连贯、H3 脱敏、只补缺失/单段重出纯函数、首帧未检/失败区分、空 prompt 留痕/交付完整 | ⑨视频 |
| `finalize/` | 成片 AIGC 隐式标识、音轨探测与静音成片告警、角色音色/分镜时间轴/字幕去 ID、Edge 线上音色校验 | ⑫成片 |
| `model/` | 模型 Manifest 合同、用量记账 | 配置中心 / 记账 |
| `webapp/` | handler AST 检查、续跑参数继承、安全删除守卫、前端增量刷新、单项资产重出、并发线程上下文继承、单集重跑 ⑧ 顺序、run.json 身份证、下游过期/交付完整度、runs gc 纯函数、Range/鉴权/body 上限/并发闸门、跨 run 资产复用、大纲/剧本编辑器、单集 ⑤ 剧本重生与 ⑦ 失败集定位 | 服务端 / 前端 |
| `canvas/` | 画布 `canvas-core` 单测 + 只读服务 HTTP 测 | 画布 app |
| `skills/` | **只有 README**：说明技能内自测的位置与调用方式 | 技能包 |
| `legacy/` | **只有 README**：历史一次性脚本仍然放在 `output/_tests/`（已 gitignore） | — |

公共文件：

- `_paths.py` —— 统一路径锚点（`ROOT` / `SCRIPTS` / `WEBAPP` / `SKILLS` / `STATIC`）。
- `run_all.py` —— 统一入口。
- `known_failures.json` —— 已知失败白名单（照跑照报，不计入失败、不染红套件）。修好后请删条目；当前无条目。

## 新增一个测试

1. 放到对应分类目录，命名 `selftest_<主题>.py` 或 `selftest<主题>.mjs`（`run_all` 按前缀发现）。
2. 头部用统一锚点，**不要写死父目录层数**：

```python
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
```

   Node 测试同理，用相对路径回指被侧模块，例如
   `path.resolve(__dirname, '..', '..', 'webapp', 'static')`。

3. 自测必须是**独立可执行**的：直接 `python tests/<类>/selftest_x.py` 就能跑，失败 `sys.exit(1)`。
4. 不联网、不写 C 盘；临时产物落仓库 `.tmp/` 或 `tempfile`。
5. 只读真实 run 时，用 `ROOT / "output"` 下最新目录，缺失要能跳过而不是崩。

## 为什么不搬技能自测

`skills/<pkg>/scripts/selftest.mjs` 是**技能包的一部分**：技能会被单独安装/分发，
自测跟着包走才能保证「装到别处也能自检」。搬出来会让技能包失去自洽性，
且各技能 `SKILL.md` 里写的都是包内相对路径。所以只把「项目级」测试集中到这里，
`run_all.py` 用子进程就地调用它们（会自动设置 `SHUOHAO_SKILLS_DIR`）。

## 两个常踩的坑

- **行尾**：Python 的 `Path.write_text()` / 某些编辑器会把 LF 文件写成 CRLF，
  导致整文件 diff。脚本里写文件后统一 `read_bytes().replace(b'\r\n', b'\n')` 还原。
- **变量先用后定义**：`pyflakes` 能抓（`tests/script/selftest_undefined_name.py` 已覆盖
  `webapp/*.py`）。这类错误会被流水线的 `except Exception` 吞成「步骤失败」，很难现场定位。
