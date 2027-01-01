#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""流水线编排骨架（P5）：显式上下文 + Step 策略 + Runner 模板方法。

把原 ``run_pipeline`` 的 982 行拆成：
  * ``build_context()``  —— 初始化 + 6 个闭包 helper（源码原样搬入）
  * ``Step``             —— name / gate / should_run / run 策略对象
  * ``Runner``           —— 遍历、门控、跳过记录、早退、结果汇总
  * ``pipeline_steps.py`` —— 16 个真正干活的 Step

**业务代码逐字未改**：``run()``/``_notify()``/``_stage_on()`` 等闭包仍捕获
build_context 的局部变量（list/dict 原地修改，两边看到同一对象）；
需要跨步骤传递的标量（如 episodes_n / bible）由 Step 末尾显式回写 ctx。
"""
import sys
from pathlib import Path

_WEBAPP_DIR = Path(__file__).parent.resolve()
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))
from app_state import SCRIPTS_DIR
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import copy
import json
import os
import time
from pathlib import Path
from app_state import (
    KeyPool, MASTER_KEY_ENV, PLACEHOLDER_KEYS, PROJECT_ROOT,
)
from creds import (
    get_fallback_chain, get_master_key, load_models, profile_usable, resolve_key, resolve_profile_keys,
)
from llm import _llm_spec, effective_proxy
import job_runtime as _jr
from job_runtime import (
    _PipelineCancelled, _set_current_job, _set_current_run_dir, run_checked,
)
# 告警 sidecar：报告页顶部的「执行告警」面板读它（run_warnings 零依赖，不拖重依赖）
from run_warnings import write_run_warnings
from artifact_checks import append_run_checks


def _usage_totals(path):
    """读 .usage.jsonl 的累计值；坏行/半行直接跳过，绝不影响主流程。"""
    total = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if not isinstance(d, dict):
                    continue
                total["calls"] += int(d.get("calls") or 0)
                total["prompt_tokens"] += int(d.get("prompt_tokens") or 0)
                total["completion_tokens"] += int(d.get("completion_tokens") or 0)
                total["total_tokens"] += int(d.get("total_tokens") or 0)
    except Exception:
        pass
    return total


def _record_step_usage(ctx, step, before):
    """把一步前后的 usage 差写进 ctx.usage_by_step，并刷新 run.json。

    只做增量：某步没有 LLM/图片/视频调用时不会新增键。异步视频回调可能在
    下一步才落账，会记到下一步，这是边界采样的已知误差。
    """
    try:
        path = Path(getattr(ctx, "output_path")) / ".usage.jsonl"
        after = _usage_totals(path)
        delta = {k: after.get(k, 0) - before.get(k, 0) for k in after}
        if not any(delta.values()):
            return
        label = step.label or step.name
        book = getattr(ctx, "usage_by_step", None)
        if not isinstance(book, dict):
            book = {}
            ctx.usage_by_step = book
        cur = book.get(label) or {}
        book[label] = {k: int(cur.get(k, 0)) + int(delta.get(k, 0)) for k in delta}
        try:
            from run_manifest import update_usage
            update_usage(ctx.output_path, usage_by_step=book)
        except Exception:
            pass
    except Exception:
        pass

# 六步向导粗粒度阶段 → 细粒度 gate 的别名表。原为 build_context 内的局部字典，
# 提到模块级供 Runner 判断「本次 stage_plan 点名了哪些门控阶段」时复用，
# 内容一字未改（build_context 里仍以 _WIZARD_ALIASES 局部名引用）。
WIZARD_ALIASES = {
    "project":    [],
    "script":     ["script"],
    "assets":     ["characters", "art", "assets_chars"],
    "storyboard": ["storyboard_pre", "storyboard"],
    # ⑩ 已前移到 ⑨ 之前：把 qc 归到 generate，六步向导点「生成」才会按
    # ⑧关键帧 → ⑩漂移检测（+重出/门禁）→ ⑨视频 的顺序跑完整闭环。
    "generate":   ["keyframes", "qc", "videos"],
    "assembly":   ["concat", "finalize"],
}


class PipelineContext:
    """一次运行的显式上下文：属性即原 run_pipeline 的局部状态。"""

    def __init__(self, **attrs):
        self.__dict__.update(attrs)
        # 十视图缺失集合：⑥ 补跑后仍缺 ten-view.v1.png 的角色名。
        # 供 ⑧ 关键帧读取并在汇总时告警（不阻断，但让下游感知一致性风险）。
        self.tv_incomplete = set()


class Step:
    """策略对象：一个可替换、可单测的流水线步骤。"""

    def __init__(self, name, fn, gate="", label=""):
        self.name, self.fn, self.gate, self.label = name, fn, gate, label

    def should_run(self, ctx):
        """无 gate = 无条件执行；有 gate = 查 stage_plan（未提供时全开）。"""
        return not self.gate or ctx.stage_on(self.gate)

    def run(self, ctx):
        return self.fn(ctx)

    def __repr__(self):
        return f"<Step {self.name} gate={self.gate or '-'}>"


class Runner:
    """模板方法：只管编排，不碰业务。"""

    def __init__(self, steps):
        self.steps = list(steps)

    @staticmethod
    def _plan_keys(ctx):
        """展开 stage_plan 点名的门控 key（粗粒度六步别名 → 细粒度 gate）。"""
        keys = set()
        for _s in (ctx.cfg.get("stage_plan") or []):
            keys.add(_s)
            keys.update(WIZARD_ALIASES.get(_s, []))
        return keys

    @staticmethod
    def _skip_reachable(steps, idx, plan_keys):
        """步进模式：这个被跳过的阶段之后，还有本次要点名的门控阶段吗？

        没有 → 它属于「当前步骤之后、用户还没走到」的阶段，不该预先写成
        「(阶段跳过)」。否则一次只跑 project 的运行会把后面 11 个阶段全铺进
        steps，详情里看着像整条流水线都跑过、圆点也全变「已跳过」。
        非 step 模式（六步向导 / 全量）恒返回 True，保持原语义。
        """
        if plan_keys is None:
            return True
        return any(s.gate and s.gate in plan_keys for s in steps[idx:])

    def run(self, ctx):
        # _step_mode 由 server 按 job.mode 注入 cfg；只在步进模式启用尾部跳过抑制。
        plan_keys = self._plan_keys(ctx) if ctx.cfg.get("_step_mode") else None
        for idx, step in enumerate(self.steps):
            # 取消门禁（Step 边界）：用户点「停止」后主循环必须立刻中断。
            # 此前只有 ctx.run() 内部检查取消，且命中时只是「记一条 cancelled 后
            # return None」的软跳过，主循环仍会把剩余 Step 全部走一遍；Step 里的
            # 内联代码（⓪编排自检 / ②b④a LLM 填充 / ④c场景图归位 / ③圣经卡 /
            # ⑦分镜切镜）没有取消门禁，取消后照样执行，又因上游产物被跳过而报
            # Errno 2 / board.json 不存在，看起来像「取消了还在往下跑」。
            # 现在在 Step 边界统一检查：命中即补一条汇总并 break，_finish() 正常
            # 收尾，server.run_job 的 _cancel 分支仍会把任务落 cancelled。
            _is_cancelled = getattr(ctx, "is_cancelled", None)
            if callable(_is_cancelled) and _is_cancelled():
                _steps = getattr(ctx, "steps", None)
                if _steps is not None:
                    # 取消来源（用户点停止 / 删除级联 / 看门狗）由 job_runtime 记在
                    # job["cancel_source"]；写进汇总步骤，用户不必再去猜「谁取消的」。
                    try:
                        _src = _jr._job_cancel_source(getattr(ctx, "job_id", "") or "")
                    except Exception:
                        _src = ""
                    _steps.append({
                        "name": "任务已取消，后续步骤已全部跳过",
                        "status": "cancelled",
                        "stderr": "流水线在「%s」之前终止%s" % (
                            (step.label or step.name),
                            ("（取消来源：%s）" % _src) if _src else ""),
                    })
                _notify = getattr(ctx, "notify", None)
                if callable(_notify):
                    _notify()
                break
            if not step.should_run(ctx):
                if self._skip_reachable(self.steps, idx, plan_keys):
                    ctx.stage_skip(step.label, step.gate)
                continue
            _usage_before = _usage_totals(Path(getattr(ctx, "output_path")) / ".usage.jsonl")
            # P63：给这一步挂心跳壳。主链的长步骤几乎都是进程内的网络等待
            # （LLM 填卡、图像/视频接口、报告渲染），没有子进程可探，也只有"还在不在"
            # 这一个问题可问。壳只写台账、不判卡、不杀进程；cfg.beat_steps=0 可关。
            _sh = None
            _hbk = None
            try:
                from lanes import heartbeat as _hbk
                _sh = _hbk.step_shell(ctx, since=len(getattr(ctx, "steps", []) or []),
                                      name=(step.label or step.name))
                _sh.start()
            except Exception:
                _sh = None
            # P64：这一步的"开工/收工"两行由**主线程**自己写，不依赖心跳线程。
            # 线程抢不到 GIL 时心跳会整段空白（P63 三跑都是），但主线程不需要抢——
            # 它就在干活。所以哪怕中间一行心跳都没有，每大步至少还有这两行，
            # "这一步花了多久"永远答得出来。
            _t_in = time.time()
            _stage = step.label or step.name
            try:
                if _hbk is not None:
                    _hbk.mark_stage(getattr(ctx, "output_path", None), _stage,
                                    "step_in", job=(getattr(ctx, "job_id", "") or ""))
            except Exception:
                pass
            _verdict = ""
            # P130：进这一步之前 ctx.errors 有多长。出来以后比一下——
            # ctx.run() 失败时会先往 errors 里记一句再 return None（strict=False 才不记），
            # 步骤自己不抛异常、顺手 return 了，于是这一步在页面上是绿的，任务却是红的。
            # 绿步红任务、列表行还只有四个字「失败（原因未回传）」——都是这一处的账。
            _errs = getattr(ctx, "errors", None)
            _err_before = len(_errs) if isinstance(_errs, list) else None
            try:
                result = step.run(ctx)
            except _jr._PipelineCancelled as e:
                _verdict = "cancelled"
                # 步骤内部（如 ⑪ 拼集合集时被杀掉的 ffmpeg）抛出的取消：这不是失败，
                # 直接补一条 cancelled 汇总并结束本次运行。否则会被下面的兜底
                # except Exception 记成「⑪合集 fail」，再靠下一轮边界检查才 break，
                # 用户看到的就是「点了停止 → 显示这一步失败 → 又跳一步」。
                _steps = getattr(ctx, "steps", None)
                if _steps is not None:
                    try:
                        _src = _jr._job_cancel_source(getattr(ctx, "job_id", "") or "")
                    except Exception:
                        _src = ""
                    _steps.append({
                        "name": "任务已取消，后续步骤已全部跳过",
                        "status": "cancelled",
                        "stderr": "流水线在「%s」执行中被停止%s" % (
                            (step.label or step.name),
                            ("（取消来源：%s）" % _src) if _src else ""),
                    })
                _notify = getattr(ctx, "notify", None)
                if callable(_notify):
                    _notify()
                break
            except Exception as e:
                _verdict = "fail"
                # 以前这里没有兜底：任一步抛异常 → 线程直接死 → 看门狗只报
                # 「任务线程已退出但没有写入结果（可能被异常终止）」，
                # 既没有 traceback、也没说是哪一步炸的，事后完全无从查起。
                # 现在：记一条 failed 步骤 + 完整堆栈 + 继续往下跑，
                # 让用户能看见「哪一步失败、为什么」，其余阶段的产物照常产出。
                import traceback as _tb
                _tb_text = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                _steps = getattr(ctx, "steps", None)
                if _steps is not None:
                    _steps.append({
                        "name": step.label or step.name,
                        "status": "fail",
                        "stderr": "%s: %s" % (type(e).__name__, str(e)[:400]),
                    })
                try:
                    sys.stderr.write("[pipeline-step] %s 失败: %s\n%s\n"
                                     % (step.label or step.name, str(e)[:200], _tb_text))
                except Exception:
                    pass
                _warnings = getattr(ctx, "warnings", None)
                if isinstance(_warnings, list):
                    _warnings.append("%s 步骤失败: %s" % (step.label or step.name, str(e)[:160]))
                _notify = getattr(ctx, "notify", None)
                if callable(_notify):
                    _notify()
                continue
            else:
                # 正常返回（没抛异常）：还要看它有没有往 ctx.errors 里记致命话。
                # 判据只有一条"变长了"，不猜内容——支路里 40 处写入点全是
                # 「缺 X / 没通过 / 不合格 / 为空 / 不完整」这一类，没有"仅供参考"的写法。
                # 唯一要放过的是取消：ctx.run() 在取消路径上不写 errors（直接 return None），
                # 真的取消会走上面的 _PipelineCancelled，所以这里不会把取消误判成失败。
                if _err_before is not None and isinstance(_errs, list) and len(_errs) > _err_before:
                    _new = [str(x) for x in _errs[_err_before:]]
                    _why = _new[-1] if _new else ""
                    _verdict = "fail"
                    _steps = getattr(ctx, "steps", None)
                    if _steps is not None:
                        _steps.append({
                            "name": step.label or step.name,
                            "status": "fail",
                            "stderr": _why[:400],
                        })
                    try:
                        sys.stderr.write("[pipeline-step] %s 没抛异常但记了错误: %s\n"
                                         % (step.label or step.name, _why[:200]))
                    except Exception:
                        pass
                    _warnings = getattr(ctx, "warnings", None)
                    if isinstance(_warnings, list):
                        _warnings.append("%s 步骤记了错误: %s" % (step.label or step.name, _why[:160]))
                    _notify = getattr(ctx, "notify", None)
                    if callable(_notify):
                        _notify()
            finally:
                _record_step_usage(ctx, step, _usage_before)
                # 主线程写"收工"这一行：真实 span + 结局（ok/fail/cancelled）。
                # 它与心跳线程无关，所以哪怕心跳整段空白，这一步的耗时也是真的。
                try:
                    if _hbk is not None:
                        _hbk.mark_stage(getattr(ctx, "output_path", None), _stage,
                                        "step_out",
                                        span=round(time.time() - _t_in, 1),
                                        verdict=(_verdict or "ok"),
                                        job=(getattr(ctx, "job_id", "") or ""))
                except Exception:
                    pass
                # 先收心跳壳再进下一步：不收尾的话线程会一直盯着 steps 列表，
                # 把下一阶段的步骤名当成自己的（P61 在支路上就是这么漏了 40 秒）。
                if _sh is not None:
                    try:
                        _sh.stop(verdict=(_verdict or ""))
                    except Exception:
                        pass
            # 步骤主动早退（如 ①大纲 缺失）：原函数在这里直接 return 结果字典，
            # 不经过末尾的 warnings 汇总，行为必须逐字保持。
            if isinstance(result, dict) and "steps" in result:
                return result
        return _finish(ctx)


def build_context(novel_text, output_dir, cfg, outline_data=None,
                  progress_callback=None, resume=False, job_id=None):
    """构造上下文：以下三段为 P5 前 run_pipeline 的初始化代码，源码原样搬入。"""
    import subprocess
    # 绑定本 worker 线程的 job_id：老函数（validate/seed/报告/重试镜头等）没显式传
    # job_id 时，run_checked 会从这里取，取消信号才能覆盖全部子进程。
    _set_current_job(job_id)
    output_path = Path(output_dir).resolve()
    # P0-3：绑定本线程 run 目录，供 webapp 进程内的 LLM 调用定位 usage 账本
    # （子进程用 env SHUOHAO_USAGE_STATE，两条链共用同一个 <run>/.usage.jsonl）。
    _set_current_run_dir(str(output_path))
    output_path.mkdir(parents=True, exist_ok=True)
    for sub in ("outline", "characters", "art", "script", "staging"):
        (output_path / sub).mkdir(parents=True, exist_ok=True)

    # P3-4.1：跨 run 资产复用。必须在写 run.json 之前做，让 run 身份证把
    # 导入的 cast/art/scene-props 一起记进 artifacts；复制失败要让任务明确失败，
    # 不能带着“看似有资产、实际缺失”的目录继续跑 ②/④。
    _reuse_report = None
    try:
        from asset_reuse import import_assets
        _reuse_report = import_assets(output_path, cfg)
    except Exception as _e:
        raise RuntimeError("复用资产失败: %s" % _e) from _e

    novel_file = output_path / "input.txt"
    # 续跑且文件已存在时跳过重写：novel_text 为空，重写只会覆盖为空串且无意义，
    # 还会触碰可能被外部进程（如 sandbox-center 句柄泄漏）锁死的路径导致续跑秒退。
    if novel_text or not (resume and novel_file.exists()):
        novel_file.write_text(novel_text or "", encoding="utf-8")
    elif not novel_text and novel_file.exists():
        # 步进「重跑本步 / 继续下一步」只传 output_dir + stage_plan，novel_text 为空。
        # 若 ①大纲首次生成失败（outline.json 未落盘），_S1_outline 会误判
        # 「未提供小说原文或 outline.json」而直接判死——这里从已有 input.txt 读回。
        # ctx.novel_text 由下方 locals() 快照带给所有 Step，一处恢复覆盖全部下游。
        try:
            novel_text = novel_file.read_text(encoding="utf-8")
        except Exception:
            pass

    # P1：run 身份证。只写一次，续跑/阶段重跑沿用第一次快照；
    # 失败不影响主流程（零副作用）。
    try:
        from run_manifest import write_initial_manifest
        write_initial_manifest(output_path, cfg=cfg, job_id=job_id,
                               stage_plan=(cfg or {}).get("stage_plan"))
    except Exception:
        pass

    env = os.environ.copy()
    # Windows 上 `python3` 在系统 PATH 里只命中 Microsoft Store 的**占位存根**
    # （%LOCALAPPDATA%\Microsoft\WindowsApps\python3.exe）：它一启动就失败并返回
    # exit 9009，且 stderr 为空。character-refs（③角色图 / ⑥十视图）里全是
    # `process.env.PYTHON || 'python3'`，于是所有出图步骤一律 exit 9009 全挂。
    # 这里把**当前正在运行的解释器**绝对路径注入子进程，保证 skill 拿到的一定可用；
    # setdefault 保留用户/部署方显式设置的 PYTHON（不抢配置）。
    env.setdefault("PYTHON", sys.executable)
    # 门控日志落到本任务目录，多个任务同时跑时不再混进项目根的 .gates.jsonl。
    env["SHUOHAO_GATE_LOG_DIR"] = str(output_path)
    # P1 失败感知 key 账本：落本任务目录，让 ④b/⑧/⑨ 各子进程（尤其 ⑨ 每段一个进程）
    # 共享「哪个 key 坏了、冷却到几点」的记忆。只存 key 哈希、绝不落明文；文件随 run 走。
    env["SHUOHAO_KEYPOOL_STATE"] = str(output_path / ".keypool-state.json")
    # P0-3 usage 记账：④b/⑧/⑨ 各子进程 + 本进程 LLM 调同一个 <run>/.usage.jsonl，
    # 让「每个 run 花了多少 token / 多少次调用」可查。append-only 跨进程安全；
    # 只记数字不记 key，缺 usage 或路径未注入时零行为。
    env["SHUOHAO_USAGE_STATE"] = str(output_path / ".usage.jsonl")
    # P72 上游故障流水账：③ 出图的闸在主进程看得见，⑨ 视频/④b 出图在子进程里
    # 各自撞、各自停手，父进程只看到一个退出码。让子进程把「撞了几次、有没有开闸、
    # 拦了几次」追加进这一个文件，父进程渲染健康表时并进同一张表。
    # 与 usage 台账同一目录、同样 append-only；只记「类型 · 主机」与计数。
    env["SHUOHAO_CIRCUIT_JOURNAL"] = str(output_path / ".circuit.jsonl")
    # 出图异步兜底（P10 契约）：把回调地址/密钥/run_id 注入子进程环境。
    # ⑥ 的链路是 pipeline_steps → character-refs.mjs → studio_tenview.py，跨了 node，
    # 只能靠 env 继承才能把配置带到真正发请求的那层；④b/⑧ 顺带共用同一份配置。
    # 未启用/取不到 key 时返回 {}，这里 update 等于什么都没做（零副作用）。
    try:
        import img_cb as _icb_img
        env.update(_icb_img.env_for(output_path))
    except Exception:
        pass

    # ── agnes key 解析：配置优先，环境变量回退；支持多 key 随机分配 + 密文存储 ──
    # 1) 收集配置中的 key（单个 agnes_api_key 或列表 agnes_api_keys，支持 enc: 密文）
    raw_sources = []
    if cfg.get("agnes_api_keys"):
        raw_sources += [str(x) for x in cfg["agnes_api_keys"]]
    if cfg.get("agnes_api_key"):
        raw_sources.append(str(cfg["agnes_api_key"]))
    # 2) 逐个解密/校验，过滤占位符
    resolved = []
    for r in raw_sources:
        k = resolve_key(r)
        if k and k not in PLACEHOLDER_KEYS:
            resolved.append(k)
    # 3) 配置优先：配置里只要有一个可用 key，就忽略环境变量；否则回退到 AGNES_API_KEY
    if not resolved:
        env_val = os.environ.get("AGNES_API_KEY", "") or ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            resolved.append(env_val)
    # ── 对话模型（LLM）：大纲 / 角色设定 / 剧本 / 补拍裁剪等所有内容生成都走它 ──
    # 用的是 config/models.json 的 llm_profile，与图片/视频同一套 profile + 多 key 池机制。
    llm_spec = _llm_spec()
    has_agnes = bool(llm_spec)
    # character-refs 等子脚本（③圣经卡/十视图）直连 apihub.agnes-ai.com，必须拿
    # 「agnes 官方 profile」的 key。绝不能用 llm_spec["pool"]：默认对话模型已切到本机
    # 8797 免 Key 网关（free-llm-gateway），其池里是占位串 "local"，注入后官方 API 会回
    # HTTP 401 Invalid token —— 表现为 ③gen-* 全部失败、face-front 报「还没有锚点」、
    # 十视图补跑空转十几分钟，而前端只看到被截断的「HTTP 40」，极难定位。
    agnes_pool = resolve_profile_keys("agnes")
    if not agnes_pool:
        # credentials.json 没配 agnes 时，回退 config.json / 环境变量里解析出的 key
        agnes_pool = KeyPool(resolved)
    if bool(agnes_pool):
        env["AGNES_API_KEY"] = agnes_pool.pick()

    # ── 图片/视频 profile 的多 key 池（用于 ④b / ⑨，按 config/models.json 的默认 profile 随机取 key）──
    models_cfg = load_models()
    _defaults = models_cfg.get("defaults", {}) or {}
    img_profile = _defaults.get("image_profile", "agnes")
    vid_profile = _defaults.get("video_profile", "agnes")
    # 故障转移链：默认 profile 在前，其余「支持该类型且真的能调用」的模型在后。
    # 主 profile 超时/503/排队时，provider_gen 会按此顺序自动切到下一个模型继续。
    img_chain = get_fallback_chain("image", models_cfg)
    vid_chain = get_fallback_chain("video", models_cfg)
    # 只把真正可用的备用模型传下去：上游日志不再刷「跳过 xxx（无可用 key）」，
    # 故障转移链里究竟剩几个、是哪几个，一眼可见。
    img_fb = ",".join([p for p in img_chain
                       if p and p != img_profile and profile_usable(p, "image", models_cfg)])
    vid_fb = ",".join([p for p in vid_chain
                       if p and p != vid_profile and profile_usable(p, "video", models_cfg)])
    # 可用性按「链上是否有可调用的 provider」判定，兼容免 key 的本地网关。
    has_img = profile_usable(img_profile, "image", models_cfg) or bool(img_fb)
    has_vid = profile_usable(vid_profile, "video", models_cfg) or bool(vid_fb)

    _proxy = effective_proxy(cfg)   # 代理探不通就直接连，避免子进程卡到超时
    if _proxy:
        env["HTTPS_PROXY"] = _proxy
        env["HTTP_PROXY"] = _proxy

    # provider_gen.py（④b场景道具 / ⑨视频）解密 credentials.json 依赖该环境变量，
    # 必须显式注入子进程，否则它拿不到主密钥 → 解不出 key → 报「profile 无可用 key」。
    _mk = get_master_key()
    if _mk:
        env[MASTER_KEY_ENV] = _mk

    steps = []
    errors = []      # 致命：缺大纲 / 剧本完全失败 —— 只有这些才判任务失败
    warnings = []    # 非致命：单角色卡失败、某集出图缺失、某段视频超时 —— 任务算成功但要提醒

    # ── 任务实时日志：步骤状态时间线 ──────────────────────────────
    # 子进程 stdout/stderr 已由 job_runtime.run_checked 逐行写进 run.log；这里
    # 再补一行「步骤开始/结束」标记，两者合成一份按时间排序的可读日志。
    # 按 (name → 最近状态) 去重，同一状态只写一次，避免高频 _notify 刷屏。
    _log_seen = {}
    _STEP_ICON = {"running": "▶", "ok": "✓", "fail": "✗", "error": "✗",
                  "warn": "△", "skip": "-", "cancelled": "⏹", "timeout": "⏱"}

    def _step_log(nm, st):
        if not job_id or not nm or _log_seen.get(nm) == st:
            return
        _log_seen[nm] = st
        _jr.runlog_line(job_id, "%s %s [%s]" % (_STEP_ICON.get(st, "·"), nm, st))

    if job_id:
        _jr.runlog_line(job_id, "==== 运行开始 %s ====" % time.strftime("%Y-%m-%d %H:%M:%S"))

    # P3-4.1：导入回执写 run.log，不额外占用 16 个 Step 的时间线位置。
    if _reuse_report and job_id:
        _rf = _reuse_report
        if _rf.get("already"):
            _jr.runlog_line(job_id, "♻️ 复用资产：已有 reuse.json，沿用既有副本（不重复复制）")
        else:
            _jr.runlog_line(
                job_id,
                "♻️ 复用资产：来源 %s；目录 %s；文件 %s；跳过已存在 %s；锁 %s"
                % (_rf.get("source_run", ""), ",".join(_rf.get("dirs") or []) or "-",
                   _rf.get("files", 0), _rf.get("skipped_existing", 0),
                   ",".join(_rf.get("locks") or []) or "-"))

    # 包住 progress_callback：所有 _notify()/内层 run() 的状态推送都会经过这里，
    # 把新增的状态变化补写进日志；原来的写 job["steps"] 回调一字不改地继续调用。
    _orig_progress_cb = progress_callback

    def _progress_with_log(snapshot):
        if job_id:
            try:
                for _s in snapshot or []:
                    _step_log(_s.get("name", ""), _s.get("status", ""))
            except Exception:
                pass
        if _orig_progress_cb:
            _orig_progress_cb(snapshot)

    progress_callback = _progress_with_log

    def _notify():
        if progress_callback:
            # 给尚无时间字段的步骤补上完成时刻（run() 包裹的子进程步骤已带 started_at/finished_at，
            # 这里只覆盖判断型 / LLM 填充等同步步骤，使其不再显示前端 new Date() 的实时时间）
            for _s in steps:
                if "ts" not in _s and "started_at" not in _s and "finished_at" not in _s:
                    _s["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
            # 深拷贝：以前 list(steps) 只是浅拷贝，内层步骤 dict 仍被 worker 与
            # /api/jobs 的 GET 线程共享，会读到「status 已翻、其它字段没补」的撕裂状态，
            # _save_job 里的 json.dumps 也可能撞上 dictionary changed size。
            progress_callback(copy.deepcopy(steps))
        # 告警 sidecar：报告页顶部的「执行告警」面板读它。
        # 每次步骤状态变化就刷新一次——报告渲染后产生的告警（⑪合集 / ⑫成片）
        # 也能在报告被打开时看到。
        # 先补下游过期提示（只读 mtime，不触发重跑），再落 sidecar。
        append_run_checks(steps, output_path, include_delivery=False)
        write_run_warnings(output_path, steps, extra=warnings)

    def _is_cancelled():
        """看门狗/用户取消信号：读内存中的 job 对象，避免只改磁盘 JSON 而 worker 看不见。"""
        try:
            # P6：必须经模块属性动态读。`from job_runtime import jobs` 是按值绑定，
            # server 后续的 bind_jobs() 只改 job_runtime 模块属性，不会更新这里的名字
            # —— P5 曾因此让取消检查永远读到默认的空 dict 与另一把 Lock。
            with _jr.jobs_lock:
                j = _jr.jobs.get(job_id)
                return bool(j and j.get("_cancel"))
        except Exception:
            return False

    def run(name, args, out_file=None, strict=True, timeout=300, cwd=None, progress_label=None,
            progress_idle_timeout=None):
        """执行一步：args 为列表（不走 shell）。
        out_file 非空时把 stdout 捕获写入该文件（替代 shell 的 `>` 重定向）。
        cwd 缺省为项目根；报告渲染等需要以产出目录为 cwd（图相对路径才对）时传入覆盖。
        strict=False 时非 0 退出记为 warn 且不计入 errors（用于 checkup / chunk 等）。
        progress_label 非空时（当前仅 ⑩ 漂移检测）让子进程 stdout 逐行读、解析其
        "[done/total]" 进度行，回填 job["progress"] 供前端显示进度条；不传则零扰动。
        progress_idle_timeout 仅配 progress_label 使用：每次进度前进就重置截止时间，
        慢但持续出结果的步骤不会被固定预算误杀；无进展超过该秒数才判超时。

        停止机制：①每步开始前检查 _cancel，已被取消则跳过该步；②用 Popen 替代 run，
        把子进程句柄挂到 job["_proc"]，看门狗判卡死时可 terminate 正在卡住的进程，
        而不是只改状态、留着 worker 继续跑（旧行为）。"""
        if _is_cancelled():
            steps.append({"name": name, "status": "cancelled",
                          "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "stderr": "任务已取消，跳过该步骤"})
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            return None
        steps.append({"name": name, "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        _step_log(name, "running")   # 日志里立刻记一行「步骤开始」，不等本步结束
        # 长步骤（尤其 ⑫ 成片，10 集 ffmpeg 可能跑数分钟）在子进程结束前也要让前端
        # 看到「running」。否则任务库仍停在上一步，界面看起来像卡死/漏步。
        if progress_callback:
            progress_callback(copy.deepcopy(steps))
        try:
            # run_checked：启动前查取消、句柄登记到全局表、运行期间每 0.3s 查取消，
            # 命中即杀整个进程树。旧版这里用裸 Popen + communicate(timeout)，
            # 用户点停止后只能干等本步超时/自然结束。
            r = run_checked(job_id, args, timeout=timeout,
                            cwd=cwd or str(PROJECT_ROOT), env=env,
                            progress_label=progress_label,
                            progress_idle_timeout=progress_idle_timeout)
            stdout, stderr = r.stdout, r.stderr
            ok = r.returncode == 0
            steps[-1]["status"] = "ok" if ok else ("warn" if not strict else "fail")
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stdout"] = (stdout or "")[:2000]
            steps[-1]["stderr"] = (stderr or "")[:2000]
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            if not ok and strict:
                errors.append(f"{name}: {(stderr or stdout or '')[:500]}")
                return None
            if out_file and stdout:
                Path(out_file).parent.mkdir(parents=True, exist_ok=True)
                Path(out_file).write_text(stdout, encoding="utf-8")
            return stdout
        except subprocess.TimeoutExpired as e:
            # run_checked 已杀掉进程树，这里只补状态。按进度续期后实际等待时间可能
            # 长于初始预算，报错用异常里记下的真实时长，别再打印旧的 timeout。
            _used = max(1, int(getattr(e, "timeout", 0) or timeout))
            steps[-1]["status"] = "timeout"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = f"超过 {_used}s 未结束，已中止"
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            if strict:
                errors.append(f"{name}: 超时（{_used}s）")
            return None
        except _PipelineCancelled:
            steps[-1]["status"] = "cancelled"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = "任务已取消"
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            raise
        except Exception as e:
            steps[-1]["status"] = "error"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            if strict:
                errors.append(f"{name}: {str(e)[:500]}")
            return None

    NODE = "node"
    look = cfg.get("default_look", "xianxia-cinematic")
    genre = cfg.get("default_genre", "仙侠古风")
    # 【增强①】题材×画风自动推荐：根据题材类型自动选择匹配的画风预设
    # 来源：《AIGC角色资产卡提取专家》规范附录「各题材‑画风映射词库」
    _GENRE_LOOK_MAP = {
        "仙侠古风": "xianxia-cinematic",
        "武侠": "wuxia",
        "古装": "xianxia-cinematic",
        "玄幻": "xianxia-cinematic",
        "都市复仇": "realistic-cinematic",
        "现代悬疑": "realistic-cinematic",
        "甜宠恋爱": "anime",
        "年代怀旧": "vintage",
        "末世": "realistic-cinematic",
        "无限流": "anime",
        "民国谍战": "vintage",
        "克苏鲁": "realistic-cinematic",
        "赛博奇幻": "cyberpunk",
        "都市职场": "realistic-cinematic",
        "二次元": "anime",
        "轻小说": "anime",
        "港风": "vintage",
    }
    if genre in _GENRE_LOOK_MAP:
        recommended = _GENRE_LOOK_MAP[genre]
        # 仅当用户未手动指定 look 时才自动推荐
        if cfg.get("default_look") == "xianxia-cinematic" and genre != "仙侠古风":
            look = recommended
            steps.append({"name": f"③画风推荐({genre}→{look})", "status": "ok"})
            _notify()
    episodes_n = int(cfg.get("default_episodes", 5) or 5)
    seg_duration = int(cfg.get("default_duration_seconds", 10) or 10)

    # ── 向导阶段门（stage gating）────────────────────────────────────
    # 六步向导：project(①)→script(④)→assets(②③④)→storyboard(⑥⑦)→generate(⑧⑨)→assembly(⑩⑪)。
    # stage_plan 未提供时所有门全开 = 原全量流水线（100% 向后兼容）。
    # 提供时只跑列表内阶段；各阶段产物落同一 output_dir，配合 resume 断点续跑/回退重跑。
    _WIZARD_ALIASES = WIZARD_ALIASES

    def _stage_on(key):
        plan = cfg.get("stage_plan")
        if not plan:
            return True
        keys = set()
        for _s in plan:
            keys.add(_s)
            keys.update(_WIZARD_ALIASES.get(_s, []))
        return key in keys

    def _stage_requested(key):
        """本次 stage_plan 是否「明确点名」要重跑该门控阶段。

        六步向导阶段运行会强制 resume=True（沿用既有产物），但 resume 的
        「文件已存在就跳过」语义会把用户点名要重跑的阶段一并吃掉
        （实测：点『⑥⑦ 分镜』→ ⑦分镜被『沿用』跳过，等于没重跑）。
        因此 resume 的三处跳过判断都要排除被点名的阶段：
          断点续跑（兜底重启 / 显式 resume）→ 照旧跳过；
          阶段重跑（stage_plan 点名）→ 强制重做该阶段产物。
        """
        return bool(cfg.get("stage_plan")) and _stage_on(key)

    def _stage_skip(label, key):
        steps.append({"name": f"{label}(阶段跳过)", "status": "skip",
                      "stderr": f"本次运行 stage_plan 不含 {key}，该段产物未重做（沿用目录已有文件）"})
        _notify()

    # 门控所需产物路径统一定义（各区域内部有同名赋值，等价无害）：
    # 后续区域（⑥⑦⑧⑨⑩⑪）引用这些变量，对应阶段被跳过时才不会 NameError。
    cast_file = output_path / "characters" / "cast.json"
    art_file = output_path / "art" / "art.json"
    script_file = output_path / "script" / "script.json"
    staging_file = output_path / "staging" / "staging.json"
    cast_dir = output_path / "cast"
    board_file = output_path / "storyboard" / "board.json"
    # outline_file 原本定义在 ①大纲 段内；这里补一个等价初值，
    # 让「大纲数组规范化」Step 与后续门控在上下文里就能拿到（路径相同，等价无害）。
    outline_file = output_path / "outline" / "outline.json"

    ctx = PipelineContext()
    ctx.run = run
    ctx.notify = _notify
    ctx.is_cancelled = _is_cancelled
    ctx.stage_on = _stage_on
    ctx.stage_requested = _stage_requested
    ctx.stage_skip = _stage_skip
    # list/dict 挂的是同一对象引用（Step 里原地修改两边都看得见）；
    # 需要跨步骤传递的标量由各 Step 末尾显式 ``ctx.xxx = xxx`` 回写。
    # 用 locals() 快照而不手写名单：Python 3 的列表推导变量不在 locals() 里，
    # 手写名单会把它们误收进来并在运行时 KeyError。
    for _k, _v in list(locals().items()):
        if not _k.startswith("__") and _k != "ctx":
            setattr(ctx, _k, _v)
    ctx.outline_file = outline_file
    return ctx


def _finish(ctx):
    """把非致命但需要人看的步骤汇总成 warnings（原 run_pipeline 尾段，逐字搬入）。"""
    errors = ctx.errors
    output_path = ctx.output_path
    steps = ctx.steps
    warnings = ctx.warnings
    # 终态把账本汇总写回 run.json；分步 usage 已由 Runner 在每步边界更新。
    try:
        from run_manifest import update_artifacts, update_usage
        update_artifacts(output_path)
        update_usage(output_path,
                     usage=_usage_totals(output_path / ".usage.jsonl"),
                     usage_by_step=getattr(ctx, "usage_by_step", None))
    except Exception:
        pass
    # 终态补一次交付完整度（只写 steps/告警，不改任务状态、不清产物）。
    # 只跑到 project/script/storyboard 的阶段任务不算交付，避免“缺 5 集”误报。
    _plan = set((getattr(ctx, "cfg", {}) or {}).get("stage_plan") or [])
    _want_delivery = (not _plan) or bool(
        _plan & {"generate", "videos", "assembly", "concat", "finalize"})
    # 交付完整度：drama 看 storyboard/board.json；支路（talk/reverse/persona）
    # 的产物清单完全不同，由 ctx.checks_fn 提供自己的校验器。drama 上下文没有
    # 这个属性 → 逐字走原路径，零回归。
    _checks_fn = getattr(ctx, "checks_fn", None)
    if callable(_checks_fn):
        try:
            _checks_fn(steps, output_path, include_delivery=_want_delivery)
        except TypeError:
            _checks_fn(steps, output_path)
    else:
        append_run_checks(steps, output_path, include_delivery=_want_delivery)
    # 把「非致命但需要人看」的步骤统一汇总成 warnings：
    # 前端以前只显示「完成/失败」，warn 步骤要展开长列表才能发现，等于没有。
    _seen = set(warnings)
    for _st in steps:
        if _st.get("status") in ("warn", "timeout", "fail"):
            _n = _st.get("name", "")
            if _n and _n not in _seen:
                _seen.add(_n)
                warnings.append(f"{_n}: 未完全成功（{_st.get('status')}），详见步骤输出")

    # 收尾再刷一次告警 sidecar（force=True 强制落盘）：
    # 上面的汇总刚把「非完全成功的步骤」写进 warnings，这批信息在
    # 最后一次 _notify() 之后才产生，不刷一次报告里就少这批。
    write_run_warnings(output_path, steps, extra=warnings, force=True)

    return {
        "steps": steps,
        "errors": errors,
        "warnings": warnings,
        "output_dir": str(output_path),
        "output_path": str(output_path),
    }
