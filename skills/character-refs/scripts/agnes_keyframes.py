#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
⑧ 第三分支：分镜关键帧出图器（agnes-image-2.5-flash，多参考图合成）。

把 storyboard.json 里每个 cut 落成一张关键帧：
  - 参考图 1：场景图（scene-props/S0x.png）
  - 参考图 2..n：该 cut 出场角色的定妆图（close 用 face-front，其余用 front-full）
  - 提示词由 cut 的 frame / shot / lens / cameraPosition / composition / eyeline / focus
    拼装，并注入角色卡的外貌与服装描述，保证同一套画风与人物。

用法：
  python agnes_keyframes.py --storyboard <storyboard.json> --refs <character-refs> \
      --scenes <scene-props> --outdir <keyframes/ep1> --ep 1 [--cut E01-01:2] [--force]

依赖：标准库 + AGNES_API_KEY + HTTPS_PROXY。
"""
import sys
import os
import re
import json
import time
import base64
import hashlib
import argparse
import threading
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from PIL import Image


# ── @角色名 精确注入 ─────────────────────────────────────
# 提示词里写「@某角色 立于廊下」，后端解析出角色名 → 只注入该角色的圣经卡/参考图。
# 比整目录 --refs 注入精确：每镜只带出场角色的参考图，避免多角色参考图互相干扰导致
# 角色外观偏移。无 @ 时回退到 cut.characters + 名称匹配（向后兼容）。
def parse_at_names(text):
    """从提示词抽取 @角色名 标记，返回去重后的名字列表（不含 @）。"""
    if not text:
        return []
    toks = re.findall(r"@([^\s@，。、；：！？,.;:!?（）()\[\]【】\"'“”‘’/\\]+)", text)
    out = []
    for t in toks:
        t = t.strip()
        if t and t not in out:
            out.append(t)
    return out


def _name_hit(tok, nm):
    if not tok or not nm:
        return False
    return tok == nm or tok in nm or nm in tok


class KeyframeTaskRecorder:
    """可选：把每镜头生成记录写入 SQLite tasks 表（失败静默，不依赖也能跑）。

    并发出图时多个 worker 会同时 record()：sqlite3 默认 check_same_thread=True
    会抛 ProgrammingError 被下面的 except 静默吞掉，记录无声丢失。故连接允许跨线程，
    并用一把锁把「查 + 写 + commit」包成原子操作。
    """
    def __init__(self, db_path, job_id):
        self.conn = None
        self._lock = threading.Lock()
        if db_path and job_id:
            try:
                import sqlite3
                self.conn = sqlite3.connect(db_path, check_same_thread=False)
                self.conn.execute("PRAGMA journal_mode=WAL")
                self.job_id = job_id
            except Exception:
                self.conn = None

    def record(self, shot_key, action, status, error=None, retries=0, output_path=None):
        if self.conn is None:
            return
        with self._lock:
            try:
                now = time.time()
                cur = self.conn.execute(
                    "SELECT id,retries FROM tasks WHERE job_id=? AND shot_key=? AND action=?",
                    (self.job_id, shot_key, action))
                row = cur.fetchone()
                if row:
                    tid, prev = row
                    self.conn.execute(
                        "UPDATE tasks SET status=?,error=?,retries=?,output_path=?,updated_at=? WHERE id=?",
                        (status, error, max(int(prev or 0), retries), output_path, now, tid))
                else:
                    self.conn.execute(
                        "INSERT INTO tasks(job_id,shot_key,action,status,error,retries,output_path,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (self.job_id, shot_key, action, status, error, retries, output_path, now, now))
                self.conn.commit()
            except Exception:
                pass

    def close(self):
        try:
            if self.conn:
                self.conn.close()
        except Exception:
            pass

# ── 配置驱动：复用 provider_gen 的 profile + 多 key 池 + 故障转移机制 ──
# 这样关键帧就不再是「硬编码直连 agnes」，而是：
#   1) 读 config/models.json 的 defaults.image_profile（默认，当前=media-gateway-image 即本机 8798 免 key 网关）；
#   2) 主模型失败自动切到备用 profile（默认 agnes，带多 key 池 → 自动轮询）。
# 参考图协议按引擎分流：agnes / media-gateway → extra_body.image；ark / openai → 顶层 image。
THIS_FILE = Path(__file__).resolve()
CHARREFS_DIR = THIS_FILE.parent            # skills/character-refs/scripts
SKILLS_DIR_KF = CHARREFS_DIR.parent       # skills/character-refs
PROJ_ROOT_KF = SKILLS_DIR_KF.parent.parent # shuohao-studio-next
SCRIPTS_KF = PROJ_ROOT_KF / "scripts"
if str(SCRIPTS_KF) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_KF))
from provider_gen import (build_provider, KeyPool, load_pool_for_profile,
                          PLACEHOLDER_KEYS, _extract_image_bytes, is_reachable,
                          comfy_local_ready, configure_async, async_asset, AsyncSubmitted,
                          _async_record_submitted)

MODELS_FILE_KF = PROJ_ROOT_KF / "config" / "models.json"
MODEL = "agnes-image-2.5-flash"

# 【参考图硬上限】agnes-image-2.5-flash 的 /v1/images/generations 一次最多接受 6 张
# 输入图，超了整请求直接 400：`too many input images: 8 provided, at most 6 allowed`，
# 且拿不到任何降级图（连「少几张也能画」的机会都没有）。
# 群戏镜头（审判殿全景之类）分镜会声明 7 个角色，加 1 张场景图就是 8 张 → 整帧必失败。
# 因此参考图必须按预算截断：场景图恒留，角色按分镜声明顺序取前 N 个（主角通常排第一），
# 多出来的角色只写进提示词（build_prompt 仍按全量 chars 描述），不再塞参考图。
MAX_INPUT_REFS = 6


def _max_input_refs():
    """本机可配置的参考图预算（默认 6，对应 agnes-image-2.5-flash 的上限）。

    换到能收更多参考图的上游（如 gpt-image 16 张）时，设
    SHUOHAO_KEYFRAME_MAX_REFS=16 即可放开，无需改代码。
    """
    try:
        n = int(str(os.environ.get("SHUOHAO_KEYFRAME_MAX_REFS", "")).strip())
        return n if n > 0 else MAX_INPUT_REFS
    except Exception:
        return MAX_INPUT_REFS


def _select_ref_chars(chars, has_scene, max_refs=None):
    """按参考图预算截断角色清单，返回 (注入参考图的角色, 被截掉的角色名)。

    顺序即优先级：cut.characters 的作者顺序（主角通常排第一）+ 文本补人追加在尾部，
    从尾部截断天然保住主角与分镜明确点到的人。场景图占 1 张额度。
    不截断的后果不是「画差一点」，而是整帧 400（agnes 单次上限 6 张）。
    """
    budget = max(0, (max_refs or _max_input_refs()) - (1 if has_scene else 0))
    kept = chars if len(chars) <= budget else chars[:budget]
    return kept, [m["name"] for m in chars[len(kept):]]

SIZE_CN = {"wide": "远景", "medium": "中景", "close": "特写"}

# 画幅用语由 main() 的 --aspect 写入；放模块级而不是加 build_prompt 参数，
# 因为它有十来处调用（含单镜重出 --cut 路径），加参数会波及全部调用点与测试。
CANVAS = {
    "16:9": "16:9 横画幅",
    "9:16": ("9:16 竖画幅（手机竖屏构图：主体居中偏上，人物头顶留空，"
             "画面底部留字幕安全区，不要按电影宽画幅构图）"),
    "1:1": "1:1 方画幅",
}
_CANVAS_LINE = CANVAS["16:9"]

# 景别强制指令：参考图容易把构图拉回全景，必须用文字把景别钉死
FRAMING = {
    "wide": "景别＝远景／全景：先交代完整环境，环境占画面主体，人物全身或大半个身子入画，可偏小；不要特写。",
    "medium": "景别＝中景：镜头推到人物腰部以上，人物占据画面高度三分之二以上，只拍上半身与手部；不要全身，不要远景，不要让环境占主体，不要把人物拍小。",
    "close": "景别＝特写：只拍人物面部与肩颈，头部占据画面高度的三分之二以上，眼睛与表情是画面重点，背景强烈虚化只剩色块与光斑；不要中景，不要全身，不要远景。",
}

# 画面文本里的泛称 → 角色 id（分镜常写「少女」「少年」而不写姓名）
# 泛称 → 角色 id 的映射**不能写死**：旧版把「少女→某 id」「弟子→另一 id」硬编码，
# 换一部戏后这些 id 指向别人，画面就会凭空多出不相干角色。地点名里含角色泛称时
# 同样不能按泛称补人，只按角色本名匹配（见主循环）。
# 现在留空表，改为「角色名前 2 字命中」动态匹配，跨题材通用。
ALIAS = []

# 角色 id -> 角色名。**运行时由 load_cid_map() 从本剧 cast.json / 目录动态构建并覆盖**
# （见 main()）；模块级刻意留空，绝不写死任何题材的角色名——旧版写死某部戏的主角表，
# 换剧时 id 全部错位，分镜说 C01 却挂上上一部戏的定妆图。
CID_NAME = {}

NEG = (
    "拼贴, 分屏, 多格漫画, 多画面, 白底, 纯白背景, 影棚背景, 灰色背景, 背景留白, "
    "文字, 字幕, 台词, 水印, logo, 边框, 签名, "
    "重复人物, 同一个人出现两次, 双胞胎, 克隆人, 镜像人物, "
    "第三人, 第三个人, 额外人物, 多余人物, 旁观者, 路人, 路人甲乙, "
    "额外老者, 额外年轻人, 额外着装一致的路人, 凭空出现的人物, 画外多余人物, "
    "群体里多出来的人, 分身, 重复脸, 两个相同的人, 两个长得一样的人, "
    "多余肢体, 畸形手指, 六指, 断肢, "
    "卡通, 动漫, 插画, 3D渲染, CG感, 塑料皮肤, 磨皮, 网红脸, "
    "过曝, 过饱和, 低质量, 模糊, 噪点"
)

# 空镜专用否定（仅 n==0 镜头追加，避免误禁正常镜头里的人物）
EMPTY_NEG = "人物, 人影, 人形, 人形剪影, 雕像人物, 远处身影, 任何人, 人群"

# 角色级额外硬约束不再按 C 编号写死：旧版把某部戏主角的服装发型、群演配色
# 直接拼进出图提示词，换剧后都市剧主角会被强加古装。
# 现在通用护栏统一落在 build_prompt()（【服装锁定】以各自定妆照为准、群体多样性由
# has_mob 提示负责）。若某角色确有额外硬约束，在其 asset.json 的 intake.promptLock
# 显式声明，由 load_char_meta() 读出、随角色 meta 注入，跨题材通用。


def _load_models_kf():
    try:
        return json.loads(MODELS_FILE_KF.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _resolve_key_pool_kf(name):
    """agnes 等需 key 的 profile：优先 credentials.json（解密），其次 AGNES_API_KEY 环境变量（排除 local 占位）。"""
    try:
        pool = load_pool_for_profile(name)
    except Exception:
        pool = None
    if pool:
        return pool
    envk = os.environ.get("AGNES_API_KEY", "")
    if envk and envk != "local" and envk not in PLACEHOLDER_KEYS:
        return KeyPool([envk])
    return None


def build_keyframe_providers(profile_arg, fallback_arg):
    """构造关键帧出图的 provider 链（故障转移顺序）。

    顺序 = [主 profile] + [备用 profile]。
    主 profile 默认读 config/models.json 的 defaults.image_profile（当前=media-gateway-image，本机 8798 免 key）；
    备用默认 agnes（带多 key 池，自动轮询）。
    注意：本地网关（media-gateway）做一次连通性探针，挂了直接跳过，不浪费每帧重试。
    """
    models = _load_models_kf()
    profiles = (models.get("profiles") or {})
    defaults = (models.get("defaults") or {})
    primary = profile_arg or defaults.get("image_profile") or "agnes"
    fo = (models.get("failover") or {})
    explicit = fo.get("image_order") or []
    if explicit:
        fallbacks = [f for f in explicit if f and f != primary]
    else:
        fb = [f.strip() for f in (fallback_arg or "").split(",") if f.strip()]
        fallbacks = fb if fb else ["agnes"]
    chain = []
    seen = set()
    for name in [primary] + fallbacks:
        if not name or name in seen:
            continue
        seen.add(name)
        p = profiles.get(name)
        if not p or not p.get("image"):
            sys.stderr.write("  [provider] 跳过 %s（无 image 配置）\n" % name)
            continue
        if not p.get("enabled", True):
            sys.stderr.write("  [provider] 跳过 %s（已停用）\n" % name)
            continue
        prov = p.get("provider", name)
        if prov == "media-gateway":
            # 本地网关免 key；先探针，挂了直接跳过（避免每帧 80s 重试浪费）
            base = (p.get("api_base") or "").rstrip("/")
            if not is_reachable(base, timeout=3):
                sys.stderr.write("  [provider] 跳过 %s（网关 %s 不可达）\n" % (name, base))
                continue
            pool = KeyPool(["__local_gateway__"])
        elif prov == "comfyui_local":
            # 本地 ComfyUI 免 key。以前落到 else 分支按「需 key profile」处理，
            # 空池直接跳过 → 整条 comfyui 通道从未真正进过关键帧 provider 链。
            ok, why = comfy_local_ready(models, timeout=3)
            if not ok:
                sys.stderr.write("  [provider] 跳过 %s（%s）\n" % (name, why))
                continue
            pool = KeyPool(["__keyless__"])
        else:
            pool = _resolve_key_pool_kf(name)
            if not pool:
                sys.stderr.write("  [provider] 跳过 %s（无可用 key）\n" % name)
                continue
        try:
            chain.append(build_provider(name, "image", models, pool, None))
        except Exception as e:
            sys.stderr.write("  [provider] 跳过 %s：%s\n" % (name, e))
    return chain


def gen_with_fallback(providers, dead, prompt, neg, size, refs_b64, id_ref_b64=""):
    """对 providers 逐个尝试；主模型失败（含网关不可达）自动切下一个，不干等。
    dead 集合跨帧共享：某 provider 一旦失败就标记，后续帧直接跳过，省时间。

    id_ref_b64 是 ⑧ 显式标注的「身份参考图」：中远景里 refs_b64[0] 是**场景图**，
    绝不能拿去给 IP-Adapter 锁人脸。只有声明 wants_id_ref 的 provider
    （ComfyUI + ipadapter）消费它，云端 provider 仍按原 4 参签名调用。
    """
    last = None
    for idx, prov in enumerate(providers):
        if idx in dead:
            continue
        try:
            sys.stderr.write("  模型[%d/%d]: %s\n" % (idx + 1, len(providers), type(prov).__name__))
            if getattr(prov, "wants_id_ref", False):
                return prov.generate_with_refs(prompt, neg, size, refs_b64, id_ref_b64=id_ref_b64)
            return prov.generate_with_refs(prompt, neg, size, refs_b64)
        except AsyncSubmitted:
            # 202 是「已受理」，不是「这个模型挂了」。若不先接管，会被下面的
            # except Exception 当故障转移：同一个 task 连发 4 次（每个 provider 一次），
            # 网关侧看到 4 个任务、回调 4 次，且 dead 集合被污染，后续帧全降级。
            raise
        except Exception as e:
            last = e
            sys.stderr.write("  [failover] %s 失败：%s；切换下一个\n" % (type(prov).__name__, str(e)[:160]))
            dead.add(idx)
    raise last or RuntimeError("所有图片模型均失败")


def b64_file(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def load_cid_map(refs_dir):
    """从产物目录动态构建 角色id → 角色名 的映射。

    旧版把某部戏的角色表写死在 CID_NAME 里，换一部戏跑时 id 会全部错位：
    分镜说 C01，脚本却去挂上一部戏主角的定妆图，于是画面里出现的是别人。
    这里优先读 Web 端产出的 characters/cast.json，读不到就按目录名排序编号
    （至少不会挂错人），连目录都列不出来时宁可返回空表也不回退写死表。
    """
    root = os.path.dirname(os.path.abspath(refs_dir.rstrip("/\\")))
    for cand in (os.path.join(root, "characters", "cast.json"),
                 os.path.join(refs_dir, "cast.json")):
        if not os.path.exists(cand):
            continue
        try:
            d = json.load(open(cand, encoding="utf-8"))
            m = {}
            for c in (d.get("characters") or []):
                cid, nm = c.get("id"), c.get("name")
                if cid and nm and os.path.isdir(os.path.join(refs_dir, nm)):
                    m[cid] = nm
            if m:
                return m
        except Exception:
            pass
    # 兜底：按目录名排序编号（至少不会把别人挂错成主角）
    try:
        names = sorted(d for d in os.listdir(refs_dir)
                       if os.path.isdir(os.path.join(refs_dir, d)))
        return {"C%02d" % (i + 1): n for i, n in enumerate(names)}
    except OSError:
        # 连目录都列不出来时宁可返回空表（不出角色参考图），也绝不回退到任何
        # 写死的角色名——把上一部戏的人挂进本剧比没有参考图更糟。
        return {}


def load_char_meta(refs_dir):
    """读每个角色 asset.json，抽取外貌/服装描述（与出定妆图时的措辞保持一致）。

    intake.promptLock 为可选的「角色级额外硬约束」，由本剧资产显式声明；
    不声明就为空（通用护栏已足够），不再按 C 编号写死任何题材外观。
    """
    meta = {}
    for cid, name in CID_NAME.items():
        ap = os.path.join(refs_dir, name, "asset.json")
        if not os.path.exists(ap):
            continue
        a = json.load(open(ap, encoding="utf-8"))
        layers = a.get("layers") or {}
        outfit = (a.get("outfits") or {}).get("default") or {}
        _lock = (a.get("intake") or {}).get("promptLock") or ""
        if isinstance(_lock, (list, tuple)):
            _lock = "；".join(str(x).strip() for x in _lock if str(x).strip())
        meta[cid] = {
            "name": name,
            "cid": cid,
            "dir": os.path.join(refs_dir, name),
            "identity": (layers.get("identity") or {}).get("en", ""),
            "face": (layers.get("face") or {}).get("en", ""),
            "hair": (layers.get("hair") or {}).get("en", ""),
            "build": (layers.get("build") or {}).get("en", ""),
            "skin": (layers.get("skin") or {}).get("en", ""),
            "top": (outfit.get("top") or {}).get("en", ""),
            "bottom": (outfit.get("bottom") or {}).get("en", ""),
            "details": [d.get("en", "") for d in (outfit.get("details") or []) if d.get("en")],
            "lock": str(_lock).strip(),
        }
    return meta


def char_block(m):
    bits = [b for b in (m["identity"], m["face"], m["hair"], m["build"], m["skin"]) if b]
    cloth = "；".join([b for b in (m["top"], m["bottom"]) if b])
    det = "，".join([d for d in m["details"] if d])
    s = "- %s：%s。" % (m["name"], "，".join(bits))
    if cloth:
        s += "着装：%s。" % cloth
    if det:
        s += "细节：%s。" % det
    return s


def _is_mob(m):
    """群体角色判定：资产里有 mob-sheet 成员表，或 member-01..N 成员视图，或 intake.group 标记为群体。"""
    try:
        a = json.load(open(os.path.join(m["dir"], "asset.json"), encoding="utf-8"))
        views = (a.get("outfits") or {}).get("default", {}).get("views") or {}
        if "mob-sheet" in views:
            return True
        if any(k.startswith("member-") for k in views):
            return True
        return bool((a.get("intake") or {}).get("group"))
    except Exception:
        return False


def pick_char_ref(m, size, key=None, ref_source=None):
    """特写用 face-front 锁脸；中景/远景用 front-full 锁全身服装。
    返回 (参考图路径, meta) 元组；meta 可能含 mob/focal/n（群体角色专用）。
    群体角色优先返回合成单张成员表 mob-sheet（仅占 1 张参考图额度）；
    key 非空时按 key 哈希算出「本镜以第 k 张脸为主」的 focal 索引，供出图提示词注入，
    让同一群演在不同镜头呈现不同面貌，解决「一堆人一个模子刻出来」的一眼假。

    ref_source（关键帧参考图来源，cfg keyframe_ref_source > env SHUOHAO_KEYFRAME_REF_SOURCE > 默认 classic）：
      classic  旧行为：face-front / front-full（零扰动默认）
      tenview  优先用十视图派生的单人参考图：特写 → ten-view-face（大头），
                中/远景 → ten-view-full（正面全身）。十视图派生的两张图出自**同一张
                圣经卡**，人物一致性比两张独立出图的 front-full/face-front 更强，
                且合并成 1 张参考图（少传图 → 少漂移）。缺失时自动回落 classic。
    """
    order = ["face-front", "front-full"] if size == "close" else ["front-full", "face-front"]
    if ref_source is None:
        ref_source = (os.environ.get("SHUOHAO_KEYFRAME_REF_SOURCE") or "classic").strip().lower()
    if ref_source not in ("classic", "tenview"):
        ref_source = "classic"
    ap = os.path.join(m["dir"], "asset.json")
    a = json.load(open(ap, encoding="utf-8"))
    views = (a.get("outfits") or {}).get("default", {}).get("views") or {}
    # 群体角色：优先用合成单张成员表（只占 1 张参考图额度）
    sheet = views.get("mob-sheet")
    if sheet:
        vers = sheet.get("versions") or []
        fp = os.path.join(m["dir"], vers[-1].get("file", "")) if vers else None
        if fp and os.path.exists(fp):
            n = int((a.get("mob") or {}).get("sheetCount", 0) or 0)
            focal = None
            if n and key is not None:
                focal = int(hashlib.md5(str(key).encode("utf-8")).hexdigest(), 16) % n
            return fp, {"mob": True, "focal": focal, "n": n}
    # 兼容旧逻辑：member-* 视图存在时仍按 key 轮选不同成员参考图
    member_keys = sorted(k for k in views if k.startswith("member-"))
    if member_keys and key is not None:
        idx = int(hashlib.md5(str(key).encode("utf-8")).hexdigest(), 16) % len(member_keys)
        for v in [member_keys[idx], *order]:
            slot = views.get(v) or {}
            vers = slot.get("versions") or []
            if not vers:
                continue
            fp = os.path.join(m["dir"], vers[-1].get("file", ""))
            if os.path.exists(fp):
                return fp, {}
    # 十视图派生的单人参考图（tenview 模式）：与旧路径同构地挑版本，缺失自动回落。
    if ref_source == "tenview":
        tv_order = ["ten-view-face", "ten-view-full"] if size == "close" else \
                   ["ten-view-full", "ten-view-face"]
        for v in tv_order:
            slot = views.get(v) or {}
            vers = slot.get("versions") or []
            if not vers:
                continue
            cur = slot.get("current")
            chosen = None
            for item in vers:
                if cur is not None and item.get("v") == cur:
                    chosen = item
                    break
            chosen = chosen or vers[-1]
            fp = os.path.join(m["dir"], chosen.get("file", ""))
            if os.path.exists(fp):
                return fp, {"from_tenview": True}
    for v in order:
        slot = views.get(v) or {}
        vers = slot.get("versions") or []
        if not vers:
            continue
        cur = slot.get("current")
        chosen = None
        for item in vers:
            if cur is not None and item.get("v") == cur:
                chosen = item
                break
        chosen = chosen or vers[-1]
        fp = os.path.join(m["dir"], chosen.get("file", ""))
        if os.path.exists(fp):
            return fp, {}
    return None, {}


def char_roster(m):
    """逐人特征描述，帮模型区分不同角色、防止克隆/幻觉。
    只写「长什么样」——位置、朝向、人数属于点名段，绝不混进来（文章 P2）。"""
    bits = []
    if m.get("identity"):
        bits.append(m["identity"])
    if m.get("face"):
        bits.append("面容：" + m["face"])
    if m.get("hair"):
        bits.append("发型：" + m["hair"])
    if m.get("build"):
        bits.append(m["build"])
    cloth = "；".join([b for b in (m.get("top"), m.get("bottom")) if b])
    if cloth:
        bits.append("着装：" + cloth)
    return "- %s：%s。" % (m["name"], " ".join(bits))


# 点名段只写「谁 / 在画面哪个位置 / 朝向 / 人数」，与人物段正交：
# 换机位只改这一段，人物段一个字不动，脸就不会跟着机位变。
_ROLL_POS_CYCLE = (("左", "正面"), ("中", "正面"), ("右", "侧身"), ("后景", "背面"))

# 同段相邻关键帧的站位连贯约束：与三套视频 prompt 的同名常量逐字一致。
# 【出场点名】段仍由 rollCall 独立维护（换机位只改那一段），本句是独立一行，
# 约束的是人物彼此的相对站位/朝向，不写进点名段、不破坏其门禁校验。
CUT_CONTINUITY_LINE = (
    "本镜延续上一镜的人物站位与朝向关系：人物彼此的相对方位、面向与所处空间位置保持不变；"
    "仅机位、景别、构图可按本镜设定改变，画面中的左右/前后/正侧随新机位重新排布，"
    "不得因此改动人物相互之间的站位与朝向。"
)

# 【dict 泄漏清洗】board.py 上游已把 art 的 anchors dict 渲染成自然语言，但旧 run 的
# board.json / CLI 独立链路仍可能残留 "{'name': .., 'desc': ..}" 字面量进 cut.frame。
# 这里做幂等兜底：识别这类 Python dict 字面量，抽成自然语言环境锚点句；其余原样保留。
# 只处理含 {'name': / {'desc': 特征的子串，不误伤正常中文描述。
_ENV_DICT_RE = re.compile(
    r"\{\s*['\u2018'](?:name|desc)\s*:([^}]+?)\}", re.S)
_ENV_NAME_RE = re.compile(
    r"\{\s*['\u2018']name\s*:\s*(?:['\u2018'\"].*?['\u2018'\"],?\s*'[\u2018']desc\s*:\s*)?(.*?)\}\s*$",
    re.S)


def _clean_frame(frame):
    """把 cut.frame 里泄漏的 anchors dict 字面量渲染成自然语言；无 dict 则原样返回。

    幂等：已是自然语言的 frame（无 {'name':..} 特征）直接返回，不影响正常数据。
    兼容 ASCII 单引号 ' 、左弯引号 `\u2018`。
    策略：找每个最外层 {} 块，从中抽 desc 值（无 desc 就取 name），丢弃键名。
    """
    s = str(frame or "").strip()
    if not s or ("{'name':" not in s and "'name':" not in s):
        return s

    def _extract_from_block(block):
        """从单个 {} 块中提取 desc（或兜底到 name）。

        block 形如 {'name': '...', 'desc': '...'} ——这是 Python dict 字面量（ASCII/中文引号混合），
        内部可能含任意标点甚至括号，所以不能用 ast.literal_eval/正则。
        改用手动状态机：遇到左单/双弯引号 → 进入字符串模式 → 遇到匹配右引号退出。
        只关心 "name" 和 "desc" 两个 key 的值。
        """
        # 找所有 key-value 对：'key': 'value' 或 "key": "value"
        kv = {}
        pos = 0
        while pos < len(block):
            # 跳过非引号和非字母开头的部分
            if block[pos] not in ("'", '"'):
                pos += 1
                continue
            quote = block[pos]
            # 尝试读 key：expecting 'name' or 'desc'（或带中文引号 \u2018/\u2019）
            start = pos + 1
            end = block.find(quote, start)
            if end < 0: break
            key = block[start:end].strip()
            pos = end + 1
            # 跳过 : 与空格
            while pos < len(block) and block[pos] in " :\t\n\r":
                pos += 1
            if pos >= len(block) or block[pos] not in ("'", '"'):
                continue
            val_quote = block[pos]
            # 读 value：找下一个同类型引号但不被转义中断的位置
            vs = pos + 1
            ve = vs
            while ve < len(block):
                if block[ve] == '\\':
                    ve += 2
                    continue
                if block[ve] == val_quote:
                    break
                ve += 1
            val = block[vs:ve]
            if key.lower() in ("name", "desc"):
                kv[key.lower()] = val
            pos = ve + 1
        return kv.get("desc") or kv.get("name") or ""

    out_chars = list(s)
    i = 0
    while i < len(out_chars):
        if out_chars[i] != '{':
            i += 1
            continue
        depth = 0
        start = i
        j = i
        while j < len(out_chars):
            if out_chars[j] == '{':
                depth += 1
            elif out_chars[j] == '}':
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= len(out_chars):
            break
        block = "".join(out_chars[start:j + 1])
        extracted = _extract_from_block(block)
        if extracted:
            out_chars[start:j + 1] = list(extracted)
            i = start + len(extracted)
        else:
            i = j + 1
    out = "".join(out_chars)
    out = re.sub(r"环境锚点：\s*[（\(]\s*[）\)]\s*$", "", out)
    return out.strip()


def _staging_places_by_name(cut):
    """从 cut.stagingPlaces（上游注入）构建 {人物名: place} 映射；没有则返回空 dict。

    staging.json places 字段（每 scene 一场位表）：
      [{id, name, present, item, side, along, posture, facing}, ...]
    其中 item=场景锚点（如"中央青石演武擂台"）、side=画面相对方位（west/东等）、
    facing=人物朝向（east/north…）。本函数把它们渲染成点名段可读的自然语言。
    """
    raw = (cut or {}).get("stagingPlaces") or []
    if not isinstance(raw, list):
        return {}
    out = {}
    for p in raw:
        if not isinstance(p, dict):
            continue
        nm = str((p.get("name") or "")).strip()
        if not nm:
            continue
        out[nm] = p
    return out


def _render_staging_placement(name, p):
    """把单个 staging place 渲染成点名段读到的站位描述（不带角色重复）。"""
    item = str((p.get("item") or "")).strip()
    side = str((p.get("side") or "")).strip().lower()
    facing = str((p.get("facing") or "")).strip()
    posture = str((p.get("posture") or "stand")).strip().lower()
    # 画面侧别转换：staging 用世界侧 west/east… 但点名段需要屏幕侧 左/右/中/后景
    SIDE_ZH_MAP = {"left": "左", "right": "右", "center": "中", "centre": "中",
                   "front": "前景", "back": "后景", "behind": "后景"}
    post_zh_map = {"stand": "站立", "sit": "坐", "kneel": "跪"}
    part = [item] if item else []
    if side in SIDE_ZH_MAP:
        part.append(SIDE_ZH_MAP[side])
    if posture in post_zh_map:
        part.append(post_zh_map[posture])
    if facing:
        part.append("面%s" % facing)
    return "、".join(part)


def roll_call_text(cut, chars):
    """优先用 board.json 已写好的 cut.rollCall（fix-roll-call 产物，含显式人数）；
    旧 run 没有该字段时，先尝试从 stagingPlaces（上游已注入真实坐标）渲染点名段，
    保底才回落固定 POS_CYCLE。"""
    rc = str((cut or {}).get("rollCall") or "").strip()
    if rc:
        return rc
    n = len(chars)
    bits = []
    # 【根治站位降维】stagingPlaces 带真实坐标时用它；兜底仍用 _ROLL_POS_CYCLE 保向后兼容。
    places_by_name = _staging_places_by_name(cut)
    staged_used = set()
    for m in chars:
        nm = (m.get("name") or "")
        if nm and nm in places_by_name:
            p = places_by_name[nm]
            part = _render_staging_placement(nm, p)
            bits.append("%s（%s）" % (nm, part))
            staged_used.add(nm)
    unmatched = [x for x in chars if (x.get("name") or "") not in staged_used]
    if not unmatched:
        extras = (cut or {}).get("extrasCount") or (cut or {}).get("extras") or 0
        try:
            extras = int(extras)
        except (TypeError, ValueError):
            extras = 0
        if extras > 0:
            bits.append("群演×%d（后景，面貌各异）" % extras)
            n += extras
        bits.append("人数：%d 人" % n)
        return "、".join(bits) + "。"
    # 兜底：部分角色有坐标、部分没有 → 没坐标的按旧循环补位（幂等、可复现）
    for i, m in enumerate(unmatched):
        side, facing = _ROLL_POS_CYCLE[i % len(_ROLL_POS_CYCLE)]
        bits.append("%s（%s，%s）" % (m["name"], side, facing))
    extras = (cut or {}).get("extrasCount") or (cut or {}).get("extras") or 0
    try:
        extras = int(extras)
    except (TypeError, ValueError):
        extras = 0
    if extras > 0:
        bits.append("群演×%d（后景，面貌各异）" % extras)
        n += extras
    bits.append("人数：%d 人" % n)
    return "、".join(bits) + "。"


def build_prompt(cut, seg, scene_name, lighting, chars, ref_notes, has_scene=True, extra_neg="",
                 continuity=""):
    lines = []
    size = cut.get("size", "medium")
    lines.append("写实电影感剧照，真人实拍质感，电影级调色，%s。" % _CANVAS_LINE)
    lines.append("【景别（必须严格遵守）】" + FRAMING.get(size, FRAMING["medium"]))
    lines.append("【画面】%s" % _clean_frame(cut.get("frame", "")))
    lines.append(
        "【镜头语言】%s；%s；%s；%s；视线 %s；对焦 %s；稳定度 %s。"
        % (
            cut.get("camera", ""),
            cut.get("lens", ""),
            cut.get("cameraPosition", ""),
            cut.get("composition", ""),
            cut.get("eyeline", ""),
            cut.get("focus", ""),
            cut.get("stability", ""),
        )
    )
    if has_scene:
        lines.append(
            "【场景】%s（%s）。环境严格参考场景参考图，保留其建筑结构、材质、光位方向与整体色调。"
            % (scene_name, lighting)
        )
    else:
        lines.append(
            "【场景】%s（%s）。背景为该场景的强烈虚化版本，只保留其色调、光位方与建筑轮廓，不要出现白底或影棚灰底。"
            % (scene_name, lighting)
        )
    if ref_notes:
        lines.append("【参考图对应】" + "；".join(ref_notes) + "。")
    n = len(chars)
    if n == 0:
        lines.append("【人物数量】本镜头画面中恰好有 0 个人物。")
        lines.append(
            "【人物】本镜头为纯环境空镜，画面中绝对空无一人，没有任何人物、人影、人形剪影、"
            "雕像人物或远处身影；只呈现场景空间、建筑结构与光影氛围。"
        )
    else:
        lines.append("【人物数量】本镜头画面中恰好有 %d 个人物，绝不多于也不少于此数，"
                     "不含任何旁观者、路人、额外老者或额外年轻人。" % n)
        lines.append("【人物（只定义长相/年龄/发型/服装，与机位无关；必须与各自参考图 100%% 一致，不得换脸换装）】")
        for m in chars:
            lines.append(char_roster(m))
            # 角色级额外硬约束只从本剧 asset.json 的 intake.promptLock 动态读取；
            # 不再按 C 编号写死任何题材外观（旧版 C01 古装 / C06 宗门弟子群）。
            lock = m.get("lock") or ""
            if lock:
                lines.append("  · 锁定：%s" % lock)
        # 【P2 点名段】与人物段分离：这里只写谁 / 位置 / 朝向 / 人数。
        # 换机位、换景别只改这一段，上面的【人物】段逐字复制，脸不随机位漂移。
        lines.append("【出场点名（只定义谁在画面哪个位置、朝向与人数；换机位只改这一段）】"
                     + roll_call_text(cut, chars))
        if continuity:
            lines.append("【镜头连续性】" + continuity)
        if n == 1:
            only = chars[0]["name"]
            lines.append("画面中只有「%s」一人，绝不可出现第二张脸、第二个人物、克隆或分身；"
                         "除「%s」外画面里不得有任何其他人。" % (only, only))
            # 旧版按某个 C 编号豁免「正常人类」护栏（那是某部戏的妖化角色）。
            # 改为「以定妆照为准」的通用表述：定妆照里没有的非人特征一律不得凭空添加，
            # 本剧是人是妖都成立，跨题材不再需要按编号豁免。
            lines.append("「%s」的长相与双手严格以参考定妆照为准；不得凭空添加定妆照中没有的"
                         "利爪、兽爪、妖化或其它非人特征。" % only)
        else:
            names = "、".join(m["name"] for m in chars)
            lines.append("画面中恰好是上述 %d 人（%s），每人各出现一次，一一对应，"
                         "不得重复、不得克隆、不得凭空多出第三人"
                         "（尤其不得多出与主角装束相似的老者或年轻人）。" % (n, names))
    lines.append(
        "【服装锁定】所有人物服装颜色与款式以各自参考定妆照为准；"
        "若画面描述文字与定妆照服装有冲突，一律以定妆照为准，忽略描述文字里的服装措辞。"
    )
    lines.append(
        "【光影】电影级布光，贴合场景光源方向；浅景深；真实皮肤质感与布料褶皱；空气中有细微尘埃与光晕。"
    )
    lines.append(
        "【再次强调景别】这一帧必须是「%s」——%s"
        % (SIZE_CN.get(size, size), FRAMING.get(size, FRAMING["medium"]).split("：", 1)[-1])
    )
    lines.append(
        "【硬性要求】单幅完整画面，不是拼贴、不是分屏、不是多格；背景必须是场景实景，"
        "绝对不要纯白或影棚灰底；人物解剖完整、无多余肢体；画面内无任何字幕、文字、水印、边框、logo；"
        "人物数量严格等于上述【人物数量】，多一人少一人都算错误。"
    )
    out = "\n".join(lines)
    if extra_neg:
        out += "\n【额外避免（本镜头专用）】" + extra_neg + "。"
    return out


def parse_size(size, tw=1280, th=720):
    """把 ``宽x高`` 解析成 (宽, 高)；缺省/不合法回落到传进来的默认值。"""
    try:
        w, h = str(size or "").lower().replace("×", "x").split("x")
        w, h = int(w), int(h)
        if w > 0 and h > 0:
            return w, h
    except Exception:
        pass
    return tw, th


def normalize_to(path, tw=1280, th=720):
    """按目标宽高居中裁切再缩放。

    2026-12-18：这里原本写死 1280×720（normalize_16x9），竖屏出图被它二次裁成横图，
    ⑧ 的 --size 720x1280 等于白传。改成跟 --size 同口径，横屏行为逐像素不变。
    """
    im = Image.open(path).convert("RGB")
    w, h = im.size
    tgt = tw / th
    if w / h > tgt:
        nw = int(round(h * tgt))
        x = (w - nw) // 2
        im = im.crop((x, 0, x + nw, h))
    else:
        nh = int(round(w / tgt))
        y = (h - nh) // 2
        im = im.crop((0, y, w, y + nh))
    im = im.resize((tw, th), Image.LANCZOS)
    im.save(path, optimize=True)


def make_thumb(src, dst, max_w=400):
    """生成 400px 宽缩略图（webp）。已存在则跳过。失败静默返回 False。"""
    if os.path.exists(dst):
        return True
    try:
        im = Image.open(src).convert("RGB")
        w, h = im.size
        if w <= max_w:
            im.save(dst, "WEBP", quality=82)
            return True
        nh = int(round(h * max_w / w))
        im = im.resize((max_w, nh), Image.LANCZOS)
        im.save(dst, "WEBP", quality=82)
        return True
    except Exception as e:
        sys.stderr.write("  缩略图生成失败 %s: %s\n" % (os.path.basename(dst), e))
        return False


def keyframe_refs_fingerprint(paths):
    """参考图的轻量指纹：文件名 + 大小 + mtime_ns。

    不读图内容：跳过判断在 base64 之前，读 200+ 张 0.6MB 的图只为算 hash 不划算。
    参考图被替换时大小/mtime 会变；同大小同 mtime 的极端情况留给 --force。
    """
    h = hashlib.sha256()
    for p in paths or []:
        try:
            st = os.stat(p)
            h.update(os.path.basename(str(p)).encode("utf-8", "replace"))
            h.update(b"\0")
            h.update(str(st.st_size).encode("ascii"))
            h.update(b"\0")
            h.update(str(st.st_mtime_ns).encode("ascii"))
        except Exception:
            h.update(os.path.basename(str(p)).encode("utf-8", "replace"))
        h.update(b"\n")
    return h.hexdigest()


def keyframe_cut_changed(prev, prompt, prompt_sha, refs_sha):
    """已存在的帧还能不能复用。

    新 manifest 有 promptSha/refsSha → 严格比指纹。
    旧 manifest 只有 prompt → 直接比当次拼出来的 prompt（能抓住 frame/shot/镜头参数变化），
    比不到才判“变了”；宁可多出一张，不拿旧帧冒充新分镜。
    """
    if not isinstance(prev, dict):
        return True
    old_prompt_sha = str(prev.get("promptSha") or "")
    if old_prompt_sha:
        if old_prompt_sha != prompt_sha:
            return True
        old_refs_sha = str(prev.get("refsSha") or "")
        return bool(old_refs_sha) and old_refs_sha != refs_sha
    old_prompt = prev.get("prompt")
    if isinstance(old_prompt, str):
        return old_prompt != prompt
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--storyboard", required=True)
    ap.add_argument("--refs", required=True)
    ap.add_argument("--scenes", required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--cut", nargs="+", default=None, help="只出指定 cut，如 E01-01:2；可多个，支持 --cut E01-01:1 E01-02:3")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--size", default=None,
                    help="出图尺寸 WxH；不传时按 --aspect 取（16:9→1280x720，9:16→720x1280）")
    # 画幅：只影响「提示词里的画幅用语」与默认尺寸，不改构图逻辑。
    # 竖屏不是把横屏裁一刀——提示词必须明确提出竖构图（主体居中偏上、留字幕安全区），
    # 否则模型仍按电影宽画幅构图，成片上下会切到脸。
    ap.add_argument("--aspect", default="16:9", choices=["16:9", "9:16", "1:1"],
                    help="画幅口径；配合 --size 使用，默认 16:9（旧行为）")
    ap.add_argument("--gap", type=float, default=4.0, help="每张之间间隔秒数，降低队列压力")
    ap.add_argument("--concurrency", type=int, default=None,
                    help="并发出图数：同一集内各镜头互不依赖，可同时请求。默认 1（串行，完全兼容旧行为）；"
                         "可由环境变量 SHUOHAO_KEYFRAME_CONCURRENCY 覆盖，上限 8")
    ap.add_argument("--profile", default=None,
                    help="图片 profile（默认读 config/models.json 的 defaults.image_profile；当前=media-gateway-image 即本机 8798 免 key 网关）")
    ap.add_argument("--fallback-profiles", default="",
                    help="备用 profile（逗号分隔），主模型失败自动切换；默认 agnes（带多 key 池，自动轮询）")
    ap.add_argument("--ref-source", default=None, choices=["classic", "tenview"],
                    help="角色参考图来源：classic=face-front/front-full（旧行为，默认）；"
                         "tenview=十视图派生的单人参考图（ten-view-face/ten-view-full，"
                         "特写用大头、中远景用正面全身），缺失自动回落 classic。"
                         "可由环境变量 SHUOHAO_KEYFRAME_REF_SOURCE 覆盖")
    ap.add_argument("--jobdb", default=None,
                    help="可选：SQLite 任务库路径，写入每镜头 task 记录（pending/running/failed/success + 错误 + 重试次数 + 产出路径），供「重试失败」使用")
    ap.add_argument("--job-id", default=None, help="可选：任务 ID（与 --jobdb 配合）")
    # 异步兜底（P10 契约）：不传则纯同步，请求体一字不改
    ap.add_argument("--callback-base", default="", help="我方回调地址；有值才启用异步兜底")
    ap.add_argument("--callback-key", default="", help="回调签名密钥（或 env SHUOHAO_IMG_CB_KEY）")
    ap.add_argument("--run-id", default="", help="run id（拼 task_id：<run_id>@<帧key>）")
    ap.add_argument("--async-dir", default="", help="异步记录目录（默认 <outdir 上级>/.img-async）")
    ap.add_argument("--async-mode", default="auto", choices=["auto", "sync", "async"])
    ap.add_argument("--max-sync-seconds", type=int, default=0)
    args = ap.parse_args()

    # 画幅：写进提示词用语 + 决定默认出图尺寸（不传 --size 时才生效）。
    global _CANVAS_LINE
    _CANVAS_LINE = CANVAS.get(args.aspect) or CANVAS["16:9"]
    if not args.size:
        args.size = "720x1280" if args.aspect == "9:16" else (
            "1024x1024" if args.aspect == "1:1" else "1280x720")

    # 异步兜底：CLI 优先，其余从环境变量继承（pipeline 注入 SHUOHAO_IMG_CB_URL 等）。
    # 三要素缺失时 configure_async 返回 False → 纯同步，payload 一字不改。
    _adir = (args.async_dir or "").strip() or \
        os.path.join(os.path.dirname(os.path.abspath(args.outdir)), ".img-async")
    # --async-mode sync 是「同步重出」的硬开关：即使父进程 env 里继承了回调三要素
    # （QC 重出步骤就跑在流水线 env 下），也彻底不启用异步 —— 否则脚本几秒就因
    # 202 返回，而调用方是同步等待语义，会拿着「重出成功」却还没有图往下走。
    _async_on = ((args.async_mode or "auto") != "sync") and configure_async(
        args.callback_base, args.callback_key, args.run_id, _adir,
        args.async_mode, args.max_sync_seconds)
    if _async_on:
        sys.stderr.write("  异步兜底已启用：run=%s dir=%s\n"
                         % (args.run_id or os.environ.get("SHUOHAO_IMG_RUN_ID"), _adir))

    # 【单项重出绕过网关缓存】--force 时给每次重出生成唯一 salt：
    # provider_gen.MediaGatewayImageProvider 读 SHUOHAO_IMG_CACHE_SALT 把它映射成
    # 一个变化的 temperature —— 进网关缓存 key（强制 miss）但不进上游 fwd（不改出图语义）。
    # 不加这个 salt 时重出会命中网关按 prompt 做的响应缓存 → 网关监控无调用、图片不换。
    # 每次重出用 时间戳+uuid 保证与上次不同；正常出图（无 --force）不设该变量，缓存照常生效。
    if args.force:
        try:
            import uuid as _uuid
            os.environ["SHUOHAO_IMG_CACHE_SALT"] = "%d-%s" % (int(time.time() * 1000), _uuid.uuid4().hex[:8])
        except Exception:
            pass

    raw_conc = args.concurrency
    if raw_conc is None:
        try:
            raw_conc = int(os.environ.get("SHUOHAO_KEYFRAME_CONCURRENCY") or 1)
        except (TypeError, ValueError):
            raw_conc = 1
    # 上限 8：网关有 queue_full / rate_limited 冷却，开太大只会把整批打成 503。
    args.concurrency = max(1, min(8, int(raw_conc)))
    rec = KeyframeTaskRecorder(args.jobdb, args.job_id)

    # 配置驱动的 provider 链：默认 profile 在前（当前=8798 免 key），agnes 在后（带 key 自动轮询）。
    providers = build_keyframe_providers(args.profile, args.fallback_profiles)
    if not providers:
        sys.stderr.write("无任何可用图片模型（默认 profile 与 agnes 均不可用）\n")
        sys.exit(2)
    sys.stderr.write("关键帧出图链：%s\n" % " → ".join(type(p).__name__ for p in providers))
    sys.stderr.write("关键帧并发：%d（gap %.1fs）\n" % (args.concurrency, args.gap))
    dead = set()  # 串行时跨帧共享：失败过的 provider 后续帧直接跳过

    sb = json.load(open(args.storyboard, encoding="utf-8"))
    ep = None
    for e in sb.get("episodes", []):
        if e.get("ep") == args.ep:
            ep = e
            break
    if not ep:
        sys.stderr.write("找不到第 %d 集\n" % args.ep)
        sys.exit(2)

    # sceneIndex -> scene 元信息
    scene_meta = {}
    for s in ep.get("seedScenes", []):
        scene_meta[s["sceneIndex"]] = {"sceneId": s.get("sceneId"), "lighting": s.get("lighting", "")}
    # 场景中文名映射 sceneId -> 场景名。
    # 查找来源按优先级（CLI 独立链路写 frames/art/art-seed.json；webapp 流水线写 run 根的 art/art.json）：
    #   1) frames/art/art-seed.json（与 --scenes 同级的 art/ 目录）
    #   2) <run根>/art/art.json（--scenes 的上两级再进 art/，webapp 实际产出位置）
    # 两个都取并合并，谁有 name 用谁，保证「场景名回落」始终有映射可用。
    scene_names = {}
    _kf_scenes_dir = os.path.dirname(args.scenes.rstrip("/\\"))  # .../run-xxx/frames
    for _art_p in (
        os.path.join(_kf_scenes_dir, "art", "art-seed.json"),
        os.path.join(os.path.dirname(_kf_scenes_dir), "art", "art.json"),
    ):
        if not os.path.exists(_art_p):
            continue
        try:
            _art = json.load(open(_art_p, encoding="utf-8"))
        except Exception:
            continue
        for _s in _art.get("scenes", []):
            _sid = str(_s.get("id") or "").strip()
            _nm = str(_s.get("name") or _sid).strip()
            if _sid and _nm and _sid not in scene_names:
                scene_names[_sid] = _nm

    global CID_NAME
    CID_NAME = load_cid_map(args.refs)
    meta = load_char_meta(args.refs)
    os.makedirs(args.outdir, exist_ok=True)
    manifest_path = os.path.join(args.outdir, "manifest.json")
    manifest = {}
    if os.path.exists(manifest_path):
        manifest = json.load(open(manifest_path, encoding="utf-8"))

    only_cuts = []  # list of (seg_id, idx|None)
    if args.cut:
        for c in args.cut:
            sp, _, ip = c.partition(":")
            only_cuts.append((sp.strip(), int(ip) if ip.strip() else None))

    # 【缺参考图告警】本镜用到的角色定妆照 / 场景图不存在时，出图会「裸奔」——
    # 画面仍会生成，但身份与场景完全不受约束，跨镜头必然不一致。
    # 以前这里静默降级（pick_char_ref 返回 None 就跳过），下游漂移检测也感知不到，
    # 于是「十视图没出来 → 关键帧裸奔」这条链一路无声。现在按集统计并在结束时汇总上报。
    missing_char_refs = {}   # 角色名 -> 涉及镜数
    missing_scene_refs = {}  # 场景名 -> 涉及镜数
    # 【参考图被预算截断】角色名 -> 涉及镜数：不是缺资产，而是「有图但塞不下」。
    # 单独统计，避免和上面的「缺资产」混为一谈（一个要补资产，一个只需知道少喂了几张）。
    trimmed_char_refs = {}

    def _cut_selected(seg_id, ci):
        if not only_cuts:
            return True
        for s, i in only_cuts:
            if s == seg_id and (i is None or i == ci):
                return True
        return False

    total, done, skipped, failed = 0, 0, 0, 0
    submitted = 0          # 网关 202 已受理、等回调的帧数（不是失败）
    # 进度行协议：父进程 run_checked 只扫 stdout 的 `[done/total]`，⑧ 步骤才能显示
    # 进度条/ETA。本集出 16 张、并发 4，一张几十秒到两分钟，不给进度就是「界面无信息」
    # （2026-12-17 报障）。prog 用 dict 是因为 finish_one 里要跨多次调用累加。
    prog = {"done": 0, "total": 0}
    tasks = []
    need_salt = False      # 有已存在的帧因分镜/参考图变化要重出 → 需绕网关缓存
    _print_lock = threading.Lock()

    def log(msg):
        with _print_lock:
            print(msg, flush=True)

    def run_one(t):
        """worker：只做「出图 + 落自己那张文件」，不碰共享 manifest / 计数器。

        同一集内各 cut 互不依赖，参考图、提示词、输出路径都是构建阶段算好的独立副本，
        因此并发是安全的；文件也是一张一文件，不会互相覆盖。
        """
        key = t["key"]
        log(t["head"])
        rec.record(key, "keyframe_gen", "running")
        t0 = time.time()
        try:
            # 并发时每任务独立 dead：N 个请求同时碰到网关瞬时 queue_full，
            # 不该把主 provider 永久拉黑、让整集都降级到备用链。串行时沿用共享 dead。
            _dead = set() if args.concurrency > 1 else dead
            # 异步兜底：登记本帧的目标落盘路径，网关 202 后由 8765 回调直写这个文件
            async_asset(key, "关键帧", os.path.abspath(t["out_png"]))
            raw = gen_with_fallback(providers, _dead, t["full_prompt"], "", args.size,
                                    t["refs_b64"], t.get("id_ref_b64", ""))
            with open(t["out_png"], "wb") as f:
                f.write(raw)
            # 归一到本次 --size（竖屏就是 720×1280，横屏仍是 1280×720）
            normalize_to(t["out_png"], *parse_size(args.size))
            make_thumb(t["out_png"], t["out_png"][:-4] + "_thumb.webp")
            rec.record(key, "keyframe_gen", "success", output_path=t["out_png"])
            return (key, True, "", time.time() - t0, os.path.getsize(t["out_png"]), False)
        except AsyncSubmitted as a:
            # 已受理 ≠ 失败：图还没出来，由回调写入 out_png。父进程等回调后再跑一遍
            # 本集（未变化的帧会 skip，只补缩略图/manifest；变了的帧会重出），所以这里不记 failed。
            # ★ 必须先落记录：8765 回调靠记录里的 dest 才知道写到 frames/E##/s##/f##.png；
            #   没有记录时它会退化到 scene-props/<asset_id>.png（真机测试踩到过）。
            try:
                _async_record_submitted(a)
            except Exception as _e:
                log("（异步记录落盘失败，不影响出图）: %s" % _e)
            rec.record(key, "keyframe_gen", "running", error="async-queued")
            return (key, False, "已提交异步生成(task_id=%s, eta=%ss)" % (a.task_id, a.eta),
                    time.time() - t0, 0, True)
        except Exception as e:
            rec.record(key, "keyframe_gen", "failed", error=str(e)[:500])
            return (key, False, str(e)[:300], time.time() - t0, 0, False)
        finally:
            # 节流仍保留：每个 worker 完成自己那张后各睡一次，N 路交错，
            # 不会瞬间对网关打满 N 个请求（gap 默认 4s）。
            if args.gap > 0:
                time.sleep(args.gap)

    def finish_one(t, key, ok, err, dt, sz, pending_async=False):
        """主线程串行汇总：manifest / 计数器 / 日志只在这里改，无竞态。

        pending_async=True 表示网关已 202 受理（不是失败）：既不进 manifest
        （文件还没出来），也不计 failed，只单独计数并在结尾汇报。
        """
        nonlocal done, failed, submitted
        if pending_async:
            submitted += 1
            log("  ⏳ %s 已提交异步（%s）" % (key, err))
        elif ok:
            done += 1
            manifest[key] = t["entry"]
            json.dump(manifest, open(manifest_path, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            log("  ✓ %s %.0fs %d bytes" % (key, dt, sz))
        else:
            failed += 1
            log("  ✗ %s 失败：%s" % (key, err))
        # 无论成功/失败/已提交都推进一格：有失败项时进度也要能到 N，否则前端永远差几格。
        if prog["total"]:
            prog["done"] += 1
            log("[%d/%d] %s %s" % (prog["done"], prog["total"], key,
                                   "已提交异步" if pending_async else ("完成" if ok else "失败")))

    for seg in ep.get("segments", []):
        if only_cuts and not any(s == seg["id"] for s, _ in only_cuts):
            continue
        sm = scene_meta.get(seg.get("sceneIndex"), {})
        scene_id = sm.get("sceneId")
        lighting = sm.get("lighting", "")
        scene_name = scene_names.get(scene_id, scene_id or "")
        # 场景图查找：候选按「实际存在的文件」命中即停，不依赖单一命名空间。
        #   ① <sceneId>.png   —— 旧 CLI 链路按 sceneId 命名
        #   ② <场景名>.png     —— ④c 归位按场景名存（webapp 主流水线实际落法）
        #   ③ <场景名 slug>.png —— 场景名含斜杠/空格时被 ④c 的 slug() 清洗成 -
        # 全部落空才留 None（下方缺参考图统计据 has_scene 判定是否该告警）。
        scene_img = None
        if scene_id:
            _slug = re.sub(r'[\s/\\:*?"<>|·]+', '-', str(scene_name or scene_id)).strip('-') or scene_id
            _scene_candidates = [
                os.path.join(args.scenes, "%s.png" % scene_id),
                os.path.join(args.scenes, "%s.png" % scene_name) if scene_name and scene_name != scene_id else None,
                os.path.join(args.scenes, "%s.png" % _slug) if _slug not in (scene_id, scene_name) else None,
            ]
            for _c in _scene_candidates:
                if _c and os.path.exists(_c):
                    scene_img = _c
                    break

        for ci, cut in enumerate(seg.get("cuts", []), start=1):
            if not _cut_selected(seg["id"], ci):
                continue
            total += 1
            key = "%s-c%d" % (seg["id"], ci)
            out_png = os.path.join(args.outdir, key + ".png")
            # 【顺序说明】跳过判断放在参考图收集之后：缺参考图统计必须覆盖「已存在的帧」，
            # 否则续跑时（帧已出、skip 掉）会把真实存在的缺参考图漏报成 0。
            # 提前 continue 会让统计只覆盖本次新出的帧，那正是我们最想告警的一批。

            cids = [c for c in (cut.get("characters") or []) if c in meta]
            # 【画内实际在场角色】= 分镜声明的 cut.characters（或 @角色精确注入）。
            # 与下面「补人」后的 cids 严格区分：cids 是「出图要注入哪些参考图」的清单，
            # ⑩ 漂移检测必须只检真正在场的人，否则会拿别人的圣经卡比对 → 整批假 fail。
            # 实测「某公寓玄关」这类地点名会被当成同名角色补进只有主角的画面。
            declared_ids = list(cids)
            # 从画面描述里补出未列入 characters 但确实在场的人物（保证服装/长相锁定）
            # 【硬约束】所有补充进来的 cid 必须真的在 meta 里有资产：
            # ⑥ 若某角色 intake-check 失败（如 cast/<角色>/asset.json 从未生成），
            # cid 映射仍会有它，旧版补进来后 chars=[meta[c]...] 直接 KeyError 崩掉整集。
            frame_txt = _clean_frame(cut.get("frame") or "")
            for cid, nm in CID_NAME.items():
                if len(cids) >= 2:
                    break
                if cid in cids or cid not in meta:
                    continue
                # 全长命中，或名字前 2 字命中（画面常写简称而 cast 里是全称）
                if nm and (nm in frame_txt or (len(nm) > 2 and nm[:2] in frame_txt)):
                    cids.append(cid)
            for word, cid in ALIAS:
                if len(cids) >= 2:
                    break
                if cid not in meta:
                    continue
                if cid not in cids and word in frame_txt:
                    cids.append(cid)
            # @角色名 精确注入：提示词含 @名 时，只注入这些角色的参考图（避免多角色互相干扰）
            at_names = parse_at_names("%s %s %s" % (frame_txt, cut.get("shot") or "", cut.get("dlg") or ""))
            if at_names:
                matched = [cid for cid, nm in CID_NAME.items()
                           if cid in meta and nm and any(_name_hit(t, nm) for t in at_names)]
                if matched:
                    cids = matched
                    declared_ids = list(matched)  # @ 精确注入也是分镜明确声明的在场角色
                    sys.stderr.write("  @角色名 命中：%s\n" % "、".join(CID_NAME[c] for c in matched))
            chars = [meta[c] for c in cids]
            # 群体角色判定：用于注入「人群脸各异」指令 + 按镜头轮选不同成员参考图
            has_mob = any(_is_mob(m) for m in chars)

            ref_imgs, ref_notes = [], []
            # 身份参考图：IP-Adapter 只锁一张脸，必须显式标注，不能按 refs 顺序猜
            # —— 中远景里 refs[0] 是场景图，群演角色的参考图是一张多脸成员表。
            # 取第一个「非群体角色」的定妆照；空镜/纯群演帧留空，由 provider 自行跳过注入。
            # 记索引而非路径：下面直接复用 refs_b64 里已编码好的同一个字符串对象，
            # 否则 271 帧会把同一张 0.6-0.8MB 定妆图重复读盘+base64，白占数百 MB 常驻内存。
            id_ref_idx = None
            # 特写不喂场景图：场景图会把构图拉回全景，特写背景本就强虚化
            has_scene = cut.get("size") != "close" and bool(scene_img) and os.path.exists(scene_img or "")
            if has_scene:
                ref_imgs.append(scene_img)
                ref_notes.append("图1 = 场景「%s」" % scene_name)
            elif cut.get("size") != "close" and scene_id:
                # 非特写镜头本应带场景参考，但场景图不存在 → 场景不受约束，跨镜头必然不一致
                missing_scene_refs[scene_name or scene_id] = missing_scene_refs.get(scene_name or scene_id, 0) + 1
            focal_hints = []
            # 【参考图预算截断】场景图已占 1 张，剩余额度给角色；超出的角色只留在提示词里。
            # 不截断的后果不是「画差一点」，而是整帧 400 失败（agnes 上限 6 张）。
            ref_chars, dropped_ref_chars = _select_ref_chars(chars, has_scene)
            if dropped_ref_chars:
                for _nm in dropped_ref_chars:
                    trimmed_char_refs[_nm] = trimmed_char_refs.get(_nm, 0) + 1
                log("  ⚠ %s 在场角色 %d 个，参考图额度只够注入 %d 个：注入「%s」，"
                    "「%s」仅靠提示词（否则整帧 400）"
                    % (key, len(chars), len(ref_chars),
                       "、".join(m["name"] for m in ref_chars) or "无",
                       "、".join(dropped_ref_chars)))
            for m in ref_chars:
                # 【变量名切勿改成 meta】meta 是 main() 里 load_char_meta() 返回的
                # 「cid → 角色资产」字典，下一个 cut 还要用；早前写成 `fp, meta = ...`
                # 会把角色字典覆盖成 pick_char_ref 的 focal 信息，第二张帧立刻
                # KeyError: 'C02'，E01-E10 十集关键帧全挂（实测 9499f21f）。
                fp, ref_meta = pick_char_ref(m, cut.get("size", "medium"), key,
                                             ref_source=args.ref_source)
                if fp:
                    ref_imgs.append(fp)
                    _rs = "十视图参考图" if ref_meta.get("from_tenview") else "定妆照"
                    ref_notes.append("图%d = 人物「%s」%s" % (len(ref_imgs) + 1, m["name"], _rs))
                    if id_ref_idx is None and not _is_mob(m):
                        id_ref_idx = len(ref_imgs) - 1
                    if ref_meta.get("focal") is not None:
                        focal_hints.append((m["name"], ref_meta["focal"], ref_meta["n"]))
                else:
                    # 定妆照缺失：本镜该角色不受身份约束（画面照样出，但跨镜头会漂）
                    missing_char_refs[m["name"]] = missing_char_refs.get(m["name"], 0) + 1

            prompt = build_prompt(cut, seg, scene_name, lighting, chars, ref_notes, has_scene,
                                  extra_neg=(EMPTY_NEG if not chars else ""),
                                  # ci 从 1 起；第 1 镜是开场站位本身，无需「延续上一镜」
                                  continuity=(CUT_CONTINUITY_LINE if ci > 1 else ""))
            # 群体镜头：明确告诉出图模型背景人群由多名面貌/年龄/身材各异的群众组成，
            # 避免「一堆人一个模子刻出来」的一眼假（与 pick_char_ref 的成员轮选互为表里）。
            if has_mob:
                prompt += ("；背景人群由多名面貌、年龄、身材各异的群众组成，每人长相、发型、神态各不相同，"
                           "切勿让画面中多人共用同一张脸或同一五官")
                if focal_hints:
                    bits = []
                    for nm, f, nn in focal_hints:
                        bits.append("「%s」以参考图里的第 %d 张面孔为主（共 %d 张各异面孔，编号见参考图）"
                                    % (nm, f + 1, nn))
                    prompt += "；" + "，".join(bits)
            # 先算当前帧的提示词/参考图指纹，再决定这张已存在的图能不能复用。
            # 旧逻辑只看“文件在不在”，改完 board 重跑 ⑧ 会全部跳过。
            _tw, _th = parse_size(args.size)
            _prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            _refs_sha = keyframe_refs_fingerprint(ref_imgs)
            entry = {
                "key": key,
                "seg": seg["id"],
                "cut": ci,
                "sceneId": scene_id,
                "sceneName": scene_name,
                "lighting": lighting,
                "size": cut.get("size"),
                "camera": cut.get("camera"),
                "lens": cut.get("lens"),
                "cameraPosition": cut.get("cameraPosition"),
                "composition": cut.get("composition"),
                "focus": cut.get("focus"),
                "characters": [m["name"] for m in chars],
                # ⑩ 专用：只含分镜声明/@注入的在场角色，不含文本补人
                "onScreenCharacters": [meta[c]["name"] for c in declared_ids],
                # 点名段留档：⑩ L3 连续性按相邻帧人数变化做确定性预检
                "rollCall": roll_call_text(cut, chars),
                "frame": cut.get("frame"),
                "shot": cut.get("shot"),
                "bears": cut.get("beats"),
                "refs": [os.path.relpath(p, args.outdir).replace("\\", "/") for p in ref_imgs],
                # 超预算被截掉的在场角色（不在 refs 里，只靠提示词描述）；无截断时不写
                **({"refDropped": dropped_ref_chars} if dropped_ref_chars else {}),
                "file": os.path.basename(out_png),
                "prompt": prompt,
                "promptSha": _prompt_sha,
                "refsSha": _refs_sha,
                "seconds": cut.get("seconds"),
            }
            _prev = manifest.get(key) or {}
            _changed = keyframe_cut_changed(_prev, prompt, _prompt_sha, _refs_sha)
            if os.path.exists(out_png) and not args.force and not _changed:
                # 尺寸也要对：画幅从 16:9 改成 9:16 时，旧图即使指纹没变也不能留，
                # 否则 ⑨ 会把横图塞进竖画幅（主体被裁两侧）。
                _cur_sz = None
                try:
                    with Image.open(out_png) as _im:
                        _cur_sz = tuple(_im.size)
                except Exception:
                    _cur_sz = None
                if _cur_sz and _cur_sz != (_tw, _th):
                    # 内容没变、只是尺寸不对（异步回调落盘的原图 / 老产物）：
                    # 本地裁一次就好，不重新花钱出图。
                    try:
                        normalize_to(out_png, _tw, _th)
                        print("· 尺寸归一 %s %sx%s → %dx%d"
                              % (key, _cur_sz[0], _cur_sz[1], _tw, _th), flush=True)
                    except Exception as _e:
                        print("· 尺寸归一失败 %s: %s" % (key, _e), flush=True)
                    manifest[key] = entry
                    rec.record(key, "keyframe_gen", "success", output_path=out_png)
                    make_thumb(out_png, out_png[:-4] + "_thumb.webp")
                    skipped += 1
                    continue
                skipped += 1
                manifest[key] = entry  # 旧 manifest 顺手补指纹，下次判断更准
                rec.record(key, "keyframe_gen", "success", output_path=out_png)
                make_thumb(out_png, out_png[:-4] + "_thumb.webp")
                print("· 跳过未变化 %s" % key, flush=True)
                continue
            # 已存在的旧图因分镜/参考图变化要重出：必须绕网关按 prompt 做的响应缓存，
            # 否则同一 prompt 直接返回旧图，等于没重出。文件缺失但指纹变了的也加 salt，
            # 避免网关缓存把旧图又吐回来。
            if not args.force and (os.path.exists(out_png) or _prev) and (_changed or not _prev):
                need_salt = True

            refs_b64 = [b64_file(p) for p in ref_imgs] if ref_imgs else []
            # 复用 refs_b64 中同一张定妆图（字符串引用，不复制、不重新读盘）
            id_ref_b64 = refs_b64[id_ref_idx] if id_ref_idx is not None else ""
            full_prompt = prompt + " | Avoid: " + NEG

            tasks.append({
                "key": key,
                "out_png": out_png,
                "full_prompt": full_prompt,
                "refs_b64": refs_b64,
                "id_ref_b64": id_ref_b64,
                "head": "→ %s [%s/%s] %s chars=%s refs=%d" % (
                    key, seg["id"], cut.get("size"), cut.get("shot", "")[:40],
                    ",".join(m["name"] for m in chars) or "空镜", len(ref_imgs)),
                "entry": entry,
            })

    # 有旧图因分镜/参考图变化要重出：给本集所有出图请求加一次 salt，强制网关 miss。
    # 未变化的帧已在上面 continue，不会因为 salt 被重烧。
    if need_salt and not args.force:
        try:
            import uuid as _uuid
            os.environ["SHUOHAO_IMG_CACHE_SALT"] = "%d-%s" % (int(time.time() * 1000), _uuid.uuid4().hex[:8])
        except Exception:
            pass

    if tasks:
        log("\n=== 本集待出图 %d 张，并发 %d ===" % (len(tasks), args.concurrency))
        prog["total"] = len(tasks)
        log("[0/%d] 本集待出图 %d 张" % (prog["total"], prog["total"]))
        if args.concurrency <= 1:
            # 完全沿用旧串行路径（含共享 dead、逐张 gap），行为与改动前一致。
            for t in tasks:
                finish_one(t, *run_one(t))
        else:
            with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
                futs = {ex.submit(run_one, t): t for t in tasks}
                for fu in as_completed(futs):
                    finish_one(futs[fu], *fu.result())

    # 只有 skipped 时 finish_one 不会落盘，这里补一次，把旧 manifest 的指纹写进去。
    if skipped:
        try:
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print("· manifest 指纹补写失败：%s" % e, flush=True)

    rec.close()
    print("\n=== 完成：成功 %d，跳过 %d，异步排队 %d，失败 %d（共 %d）==="
          % (done, skipped, submitted, failed, total))
    print("manifest: %s" % manifest_path)

    # 【缺参考图告警】落盘 + stderr 双通道上报：
    # - manifest 里加 _missingRefs（程序消费，⑩ 漂移检测与重跑判断可用）；
    # - stderr 打醒目告警行（人可读，进 pipeline 的步骤 stderr）。
    if missing_char_refs or missing_scene_refs:
        # 【键名禁忌】子键绝不能叫 characters / onScreenCharacters：
        # 下游 qc_loop 会遍历 manifest 全部键并读 val["characters"] 当"画内角色"，
        # 用那个名字会把「角色名->镜数」当成角色名列表，造出假漂移。
        # 统一用 missingCharRefs / missingSceneRefs，并加下划线前缀防误读。
        summary = {
            "missingCharRefs": missing_char_refs,
            "missingSceneRefs": missing_scene_refs,
        }
        try:
            manifest["_missingRefs"] = summary
            json.dump(manifest, open(manifest_path, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
        except Exception as e:
            print("· 缺参考图汇总写盘失败：%s" % e, flush=True)
        warn_lines = []
        for _nm, _cnt in sorted(missing_char_refs.items(), key=lambda kv: -kv[1]):
            warn_lines.append("角色「%s」缺定妆参考图（影响 %d 镜）" % (_nm, _cnt))
        for _nm, _cnt in sorted(missing_scene_refs.items(), key=lambda kv: -kv[1]):
            warn_lines.append("场景「%s」缺场景参考图（影响 %d 镜）" % (_nm, _cnt))
        print("\n⚠ 缺参考图告警（%d 项）：" % len(warn_lines), flush=True)
        for _l in warn_lines:
            print("  ⚠ " + _l, flush=True)
        print("  → 这些镜头的身份/场景不受约束，跨镜头一致性无法保证；"
              "请补齐对应资产后重跑本集", flush=True)
        sys.stderr.write("\n[keyframes] 缺参考图告警：%s\n" % "；".join(warn_lines))
    else:
        # 本轮所有参考图都已兜底命中，清除旧 run 残留的脏数据（避免下游看到已修复的假告警）。
        if "_missingRefs" in manifest:
            del manifest["_missingRefs"]
            try:
                with open(manifest_path, "w", encoding="utf-8") as f:
                    json.dump(manifest, f, ensure_ascii=False, indent=2)
            except Exception as e:
                print("· 清理 _missingRefs 写盘失败：%s" % e, flush=True)
        print("  ✓ 本集参考图完整，无缺参考图告警", flush=True)

    # 【参考图预算截断】与「缺资产」是两回事：这里角色有定妆照，只是塞不进单帧上限。
    # 单独上报，避免用户误以为要补资产；也避免像 2026-11-25 那样整帧 400 白等。
    if trimmed_char_refs:
        _lines = []
        for _nm, _cnt in sorted(trimmed_char_refs.items(), key=lambda kv: -kv[1]):
            _lines.append("角色「%s」参考图未注入（%d 镜）" % (_nm, _cnt))
        print("\n⚠ 参考图预算告警（单帧上限 %d 张）：%d 名角色的参考图被截断"
              % (_max_input_refs(), len(trimmed_char_refs)), flush=True)
        for _l in _lines:
            print("  ⚠ " + _l, flush=True)
        print("  → 画面仍按提示词画出这些人，但少了参考图约束；"
              "要更强一致性请减少同框人数，或换支持更多参考图的上游"
              "（SHUOHAO_KEYFRAME_MAX_REFS）", flush=True)
        sys.stderr.write("\n[keyframes] 参考图预算截断：%s\n" % "；".join(_lines))


if __name__ == "__main__":
    main()
