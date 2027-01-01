"""handlers_config.py — Handler 拆分 mixin（生成于 2026-11-22，此后持续手工演进）。

⚠ 禁止重跑 scripts/_split_handler_mixin.py：那是一次性迁移脚本，读的是
webapp.bak-handler-split/ 的旧快照基线，重跑会把生成后的改动整包覆盖。
要改直接编辑本文件；server.py 新增顶层函数时记得同步 from server import 列表。

依赖: from server import (零副作用, P6 已处理)。
"""
from server import (
    MASTER_KEY_ENV,
    MASTER_KEY_FILE,
    PLACEHOLDER_KEYS,
    PROJECT_ROOT,
    SKILLS_DIR,
    _LIST_VIEW_WARM,
    _MIRROR_SYNC_DONE,
    _MIRROR_SYNC_RESULT,
    _config_lock,
    _mf,
    _proxy_alive,
    _runtime_deps,
    _safe_unlink,
    atomic_write_json,
    encrypt_secret,
    get_master_key,
    get_model,
    get_model_by_profile,
    json,
    list_profiles,
    load_config,
    load_creds,
    load_models,
    mask_key,
    os,
    resolve_key,
    save_config,
    save_creds,
    save_models,
    shutil,
    time,
    urllib,
    visible_creds,
)

# 配置保存的边界：/api/config 收到的是前端回传的「整份 config」，不能做严格
# 白名单（否则新增配置项永远存不进去）。这里只做两件防御：①剔除运行期私有键
# （它们属于 job/流水线，不该污染 config.json）；②钳制已知数值键的上下限，
# 避免手改请求注入超大并发把网关打爆。
_RUNTIME_CFG_KEYS = frozenset({
    "stage_plan", "regen_outline", "output_dir", "mode", "job_id", "parent_jid",
    "steps", "status", "errors", "warnings", "result", "config", "episode",
})
_CFG_NUM_RANGES = {
    "llm_concurrency": (1, 32),
    "video_ref_max": (2, 5),
    "keyframe_concurrency": (1, 32),
    "drift_qc_concurrency": (1, 32),
    "tenview_concurrency": (1, 32),
    "cast_persona_batch": (1, 64),
    "llm_tries": (1, 10),
    "llm_timeout": (1, 3600),
    "llm_total_budget": (1, 86400),
    "llm_long_timeout": (1, 7200),
    "drift_qc_per_check_timeout": (1, 3600),
    "drift_qc_idle_timeout": (60, 86400),
    "default_episodes": (1, 200),
    "default_episode_seconds": (1, 3600),
    "default_duration": (1, 600),
    "default_duration_seconds": (1, 600),
    "qc_regen_rounds": (0, 20),
    "qc_block_max_fails": (0, 1000),
    "fallback_max_restarts": (1, 50),
    "max_concurrent_jobs": (0, 8),
}


def sanitize_config_update(incoming):
    """过滤运行期私有键 + 钳制已知数值键；其余字段原样保留。"""
    out = {}
    for k, v in (incoming or {}).items():
        if not isinstance(k, str) or k.startswith("_") or k in _RUNTIME_CFG_KEYS:
            continue
        rng = _CFG_NUM_RANGES.get(k)
        if rng and not isinstance(v, bool):
            try:
                lo, hi = rng
                v = max(lo, min(hi, int(v)))
            except (TypeError, ValueError):
                pass
        out[k] = v
    return out


class Config_Mixin:
    """Config_Mixin handler 方法集(多继承到 server.Handler)"""

    def _h_get_ping(self, ctx):
        # 只为"服务活没活"存在：不扫目录、不读 jobs.db、不序列化任务列表。
        # 桌面壳（electron/main.js 的 checkHealth）用它做就绪探测——原来探 /api/jobs，
        # 408 条任务时那条要 2.5–3.0 秒，而壳只等 1.5 秒，于是"服务明明活着"也会判成
        # 未就绪，进而去 spawn 第二个 server，被 .jobs/server.lock 挡回，白等 40 秒弹框。
        # 健康检查不该付业务查询的代价。
        pass  # no ctx fields used
        self._send_json({"ok": True, "pid": os.getpid()})
        return

    def _h_get_boot(self, ctx):
        """P77：启动/后台修复的账。ping 只回答"活没活"，这里回答"账修到哪了"。

        只读内存里的两个状态（对账结果、索引预热结果），外加一次小文件 stat，
        不扫目录、不查库 —— 它会被健康检查反复问，不能有业务代价。
        """
        pass  # no ctx fields used
        out = {"ok": True, "pid": os.getpid()}
        try:
            done = _MIRROR_SYNC_DONE.is_set()
            ms = dict(_MIRROR_SYNC_RESULT or {})
            ms["state"] = "done" if done else "running"
            out["mirror_sync"] = ms
            out["mirror_slow"] = bool(ms.get("slow"))
        except Exception:
            out["mirror_sync"] = {}
        try:
            out["list_view"] = dict(_LIST_VIEW_WARM.get("result") or {})
            out["list_view"]["done"] = bool(_LIST_VIEW_WARM.get("done"))
        except Exception:
            out["list_view"] = {}
        self._send_json(out)
        return

    def _h_get_config(self, ctx):
        pass  # no ctx fields used
        self._send_json({
            **load_config(),
            "project_root": str(PROJECT_ROOT),
        })
        return

    def _h_get_credentials(self, ctx):
        pass  # no ctx fields used
        if self.command == "GET":
            creds = load_creds()
            out = {}
            for name in creds.keys():
                # 统一走 visible_creds，与测试/回填/编辑/删除共用同一套展示下标
                vis = visible_creds(name)
                out[name] = {
                    "count": len(vis),
                    "masked": [mask_key(k) for _, k in vis],
                }
            self._send_json({
                "master_key_set": bool(get_master_key()),
                "profiles": out,
            })
            return
        self._send_json({"error": "Method not allowed"}, 405)
        return

    def _h_get_master_key(self, ctx):
        pass  # no ctx fields used
        mk = get_master_key()
        src = "none"
        if MASTER_KEY_FILE.exists():
            try:
                d = json.loads(MASTER_KEY_FILE.read_text(encoding="utf-8"))
                if (d.get("master_key") or "").strip():
                    src = "file"
            except Exception:
                pass
        if src == "none" and os.environ.get(MASTER_KEY_ENV, ""):
            src = "env"
        self._send_json({
            "set": bool(mk),
            "masked": (mk[:4] + "***" + mk[-2:]) if len(mk) > 6 else ("***" if mk else ""),
            "source": src,
        })
        return

    def _h_get_model_families(self, ctx):
        pass  # no ctx fields used
        try:
            self._send_json({"families": _mf.list_families()})
        except Exception as e:
            self._send_json({"error": str(e)}, 500)
        return

    def _h_get_models(self, ctx):
        pass  # no ctx fields used
        if self.command == "GET":
            self._send_json({
                "profiles": list_profiles(),
                "defaults": load_models().get("defaults", {}),
                "failover": load_models().get("failover", {}),
                "current_image": get_model("image"),
                "current_video": get_model("video"),
                "current_llm": get_model("llm"),
            })
        else:
            self._send_json({"error": "Method not allowed"}, 405)
        return

    def _h_get_skill_md(self, ctx):
        m = ctx.m
        md = SKILLS_DIR / m.group(1) / "SKILL.md"
        if not md.is_file():
            self._send_json({"error": f"SKILL.md 不存在: {m.group(1)}"}, 404)
            return
        self._send_json({"name": m.group(1), "content": md.read_text(encoding="utf-8", errors="replace"),
                         "mtime": int(md.stat().st_mtime)})
        return

    def _h_get_skill_snapshot(self, ctx):
        m = ctx.m
        snap = (SKILLS_DIR / m.group(1) / ".snapshots" / m.group(2)).resolve()
        snapdir = (SKILLS_DIR / m.group(1) / ".snapshots").resolve()
        if snapdir not in snap.parents or not snap.is_file():
            self._send_json({"error": "快照不存在"}, 404)
            return
        self._send_json({"name": m.group(2), "content": snap.read_text(encoding="utf-8", errors="replace"),
                         "mtime": int(snap.stat().st_mtime)})
        return

    def _h_get_skill_snapshots(self, ctx):
        m = ctx.m
        sd = SKILLS_DIR / m.group(1)
        snapdir = sd / ".snapshots"
        snaps = []
        if snapdir.is_dir():
            for f in sorted(snapdir.glob("SKILL-*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
                snaps.append({"name": f.name, "size": f.stat().st_size,
                              "mtime": int(f.stat().st_mtime), "rel": str(f.relative_to(sd)).replace(os.sep, "/")})
        self._send_json({"items": snaps[:50]})
        return

    def _h_get_skills(self, ctx):
        pass  # no ctx fields used
        # ── SKILL.md 在线编辑 ──────────────────────────────
        items = []
        if SKILLS_DIR.is_dir():
            for d in sorted(SKILLS_DIR.iterdir()):
                if not d.is_dir():
                    continue
                md = d / "SKILL.md"
                items.append({
                    "name": d.name,
                    "has_skill_md": md.is_file(),
                    "size": md.stat().st_size if md.is_file() else 0,
                    "mtime": int(md.stat().st_mtime) if md.is_file() else 0,
                    "snapshots": len(list((d / ".snapshots").glob("SKILL-*.md"))) if (d / ".snapshots").is_dir() else 0,
                })
        self._send_json({"items": items, "root": str(SKILLS_DIR)})
        return

    def _h_get_system_deps(self, ctx):
        pass  # no ctx fields used
        try:
            rep = _runtime_deps.collect()
        except Exception as _e:  # noqa: BLE001
            self._send_json({"ok": False, "missing": ["预检异常"],
                             "items": [], "error": str(_e)}, status=500)
            return
        try:
            rep["endpoints"] = {"host": self.server.server_address[0],
                                "port": self.server.server_address[1]}
        except Exception:  # noqa: BLE001
            pass
        self._send_json(rep)
        return

    def _h_get_quality_trend(self, ctx):
        """── 跨 run 质量趋势（只读产物）─────────────────────────────────────
        GET /api/quality-trend   返回 {ok, rows, text, page}

        rows 每条是一个 run：⑩ 平均分、及格线、连续性疑点占比、帧数、集数、
        画幅、分辨率、成片集数、投稿规格是否通过。没跑过 ⑩ 的 run 如实标
        qcDone=false，不拿 0 分冒充。
        """
        try:
            import quality_trend as _qt
        except Exception as _e:  # noqa: BLE001
            self._send_json({"ok": False, "error": "质量趋势模块加载失败: %s" % _e}, 500)
            return
        try:
            rows = _qt.collect()
            self._send_json({"ok": True, "rows": rows, "text": _qt._summary_text(rows),
                             "page": "output/_trend/index.html",
                             "detected": len([r for r in rows if r["qcDone"]])})
        except Exception as _e:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(_e)[:200]}, 500)
        return

    def _h_post_quality_trend(self, ctx):
        """重新生成质量趋势页（几毫秒，纯读产物）→ 返回可打开的链接。"""
        try:
            import quality_trend as _qt
            r = _qt.build()
        except Exception as _e:  # noqa: BLE001
            self._send_json({"ok": False, "error": "生成失败: %s" % str(_e)[:200]}, 500)
            return
        self._send_json({"ok": True, "msg": r["msg"],
                         "href": "/trend",
                         "detected": r["detected"], "runs": len(r["rows"])})
        return

    def _h_get_trend_page(self, ctx):
        """GET /trend —— 没有页面就先建一份再回，避免死链。"""
        from pathlib import Path
        p = Path(PROJECT_ROOT) / "output" / "_trend" / "index.html"
        if not p.is_file():
            try:
                import quality_trend as _qt
                _qt.build()
            except Exception:  # noqa: BLE001
                pass
        if not p.is_file():
            self._send_json({"error": "质量趋势暂不可用（output/ 下没有可统计的 run）"}, 404)
            return
        self._send_file(p, "text/html; charset=utf-8")
        return

    def _h_post_config(self, ctx):
        data = ctx.data
        try:
            cfg = load_config()
            cfg.update(sanitize_config_update(data))
            save_config(cfg)
            # 代理可达性随保存一并回报：填了「不在运行的代理」立刻能看见，
            # 不用等下一次出图才以「模型超时」的形式暴露问题。
            _p = (cfg.get("https_proxy") or "").strip()
            _alive = _proxy_alive(_p) if _p else True
            self._send_json({"ok": True, "proxy": _p, "proxy_alive": _alive})
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)[:200]}, 500)
        return

    def _h_post_credentials(self, ctx):
        data = ctx.data
        profile_name = data.get("profile")
        if not profile_name:
            self._send_json({"error": "Missing profile name"}, 400)
            return
        action = data.get("action", "")
        index = data.get("index")
        api_key = (data.get("key") or "").strip()
        creds = load_creds()
        raw = creds.get(profile_name)
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raw = []
        master = get_master_key() or ""
        # 前端 index 是「展示下标」（已滤占位符），映射回原始 raw 下标，
        # 保证编辑/删除精确命中用户看到的那一条（凭据混有占位符时不会错位）。
        vis = visible_creds(profile_name)
        if action == "clear":
            raw = []
        elif action == "delete" and isinstance(index, int):
            if 0 <= index < len(vis):
                ri = vis[index][0]
                raw = raw[:ri] + raw[ri + 1:]
            else:
                self._send_json({"error": "index 越界"}, 400)
                return
        elif api_key:
            if not master:
                self._send_json({"error": "未配置主密钥 SHUOHAO_MASTER_KEY，无法加密保存（密钥将以明文形式被拒绝）"}, 400)
                return
            enc = encrypt_secret(api_key, master)
            if isinstance(index, int):
                if not (0 <= index < len(vis)):
                    self._send_json({"error": "index 越界"}, 400)
                    return
                raw[vis[index][0]] = enc  # 替换指定行
            else:
                raw.append(enc)          # 新增
        else:
            self._send_json({"error": "Missing key or valid action"}, 400)
            return
        creds[profile_name] = raw
        save_creds(creds)
        shown = [mask_key(resolve_key(r)) for r in raw if resolve_key(r) not in PLACEHOLDER_KEYS]
        self._send_json({"ok": True, "count": len(shown), "masked": shown})
        return

    def _h_post_credentials_batch(self, ctx):
        data = ctx.data
        profile_name = data.get("profile")
        keys_raw = data.get("keys")
        if not profile_name:
            self._send_json({"error": "Missing profile name"}, 400)
            return
        if not isinstance(keys_raw, list) or not keys_raw:
            self._send_json({"error": "Missing keys list"}, 400)
            return
        master = get_master_key() or ""
        if not master:
            self._send_json({"error": "未配置主密钥 SHUOHAO_MASTER_KEY，无法加密保存"}, 400)
            return
        creds = load_creds()
        raw = creds.get(profile_name)
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raw = []
        added = 0
        for k in keys_raw:
            k = (str(k) or "").strip()
            if not k or k in PLACEHOLDER_KEYS:
                continue
            enc = encrypt_secret(k, master)
            raw.append(enc)
            added += 1
        creds[profile_name] = raw
        save_creds(creds)
        self._send_json({
            "ok": True,
            "added": added,
            "count": len(raw),
            "masked": [mask_key(resolve_key(r)) for r in raw],
        })
        return

    def _h_post_credentials_reveal(self, ctx):
        data = ctx.data
        profile_name = data.get("profile")
        index = data.get("index")
        if not profile_name or not isinstance(index, int):
            self._send_json({"error": "Missing profile or index"}, 400)
            return
        vis = visible_creds(profile_name)
        if not (0 <= index < len(vis)):
            self._send_json({"error": "index 越界"}, 400)
            return
        # 仅供配置页「编辑」弹窗回填当前明文；走 POST，明文不出现在 URL / 访问日志。
        self._send_json({"ok": True, "profile": profile_name, "index": index,
                         "key": vis[index][1], "masked": mask_key(vis[index][1])})
        return

    def _h_post_credentials_test(self, ctx):
        data = ctx.data
        profile_name = data.get("profile")
        if not profile_name:
            self._send_json({"error": "Missing profile"}, 400)
            return
        cfg = load_models()
        profiles = cfg.get("profiles", {})
        if profile_name not in profiles:
            self._send_json({"error": "Profile not found"}, 404)
            return
        # key 来源：① 显式传 key（兼容「测一段新 key」）；
        # ② 只传 index → 用已保存的当前 key（配置页「测试」按钮的默认行为）。
        key_val = (data.get("key") or "").strip()
        index = data.get("index")
        if not key_val and isinstance(index, int):
            vis = visible_creds(profile_name)
            if not (0 <= index < len(vis)):
                self._send_json({"error": "index 越界"}, 400)
                return
            key_val = vis[index][1]
        if not key_val:
            self._send_json({"error": "Missing key or valid index"}, 400)
            return
        profile = profiles[profile_name]
        # 优先用请求里指定的类型；没指定就按 image → video → llm 的顺序找该 profile 支持的第一个
        model_type = (data.get("type") or "").strip()
        if model_type not in ("image", "video", "llm") or not profile.get(model_type):
            model_type = ("image" if profile.get("image")
                          else "video" if profile.get("video")
                          else "llm" if profile.get("llm") else None)
        if not model_type:
            self._send_json({"error": "Profile has no image/video/llm config"}, 400)
            return
        model_cfg = profile.get(model_type) or {}
        base = (profile.get("api_base") or "").rstrip("/")
        endpoint = (model_cfg.get("endpoint") or "").lstrip("/")
        model_id = model_cfg.get("model_id", "")
        url = f"{base}/{endpoint}" if base and endpoint else ""
        if not url:
            self._send_json({"error": "Profile missing api_base or endpoint"}, 400)
            return
        try:
            import urllib.request
            import urllib.error
            if model_type == "image":
                payload = json.dumps({
                    "model": model_id,
                    "prompt": "test",
                    "size": "1024x1024",
                    "n": 1,
                }).encode()
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Authorization": f"Bearer {key_val}", "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    result = json.loads(resp.read())
                    self._send_json({"ok": True, "profile": profile_name, "type": model_type,
                                     "status": resp.status, "result": str(result)[:200]})
            elif model_type == "video":
                payload = json.dumps({
                    "model": model_id,
                    "prompt": "test",
                    "duration": 3,
                }).encode()
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Authorization": f"Bearer {key_val}", "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    body_text = resp.read().decode("utf-8", errors="replace")[:300]
                    self._send_json({"ok": True, "profile": profile_name, "type": model_type,
                                     "status": resp.status, "result": body_text})
            else:
                # 对话模型用极短的一次提问测连通性，成本远低于出图/出视频
                payload = json.dumps({
                    "model": model_id,
                    "messages": [{"role": "user", "content": "say OK"}],
                    "max_tokens": 8,
                }).encode()
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Authorization": f"Bearer {key_val}", "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    body_text = resp.read().decode("utf-8", errors="replace")[:300]
                    self._send_json({"ok": True, "profile": profile_name, "type": model_type,
                                     "status": resp.status, "result": body_text})
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:300]
            self._send_json({"ok": False, "profile": profile_name, "type": model_type,
                             "status": e.code, "error": err_body})
        except Exception as e:
            self._send_json({"ok": False, "profile": profile_name, "type": model_type,
                             "error": str(e)[:300]})
        return

    def _h_post_failover(self, ctx):
        data = ctx.data
        cfg = load_models()
        fo = cfg.setdefault("failover", {})
        if "enabled" in data:
            fo["enabled"] = bool(data["enabled"])
        profiles = cfg.get("profiles") or {}
        valid = set(profiles.keys())
        # vision 复用 llm 能力段（profile 里没有独立的 `vision` 键）
        cap_key = {"vision": "llm"}
        for t in ("llm", "image", "video", "vision"):
            key = "%s_order" % t
            if key in data:
                raw = data[key]
                if not isinstance(raw, list):
                    raw = []
                cap = cap_key.get(t, t)
                sup = set(n for n, p in profiles.items()
                          if isinstance(p, dict) and p.get(cap))
                fo[key] = [n for n in raw if n in valid and n in sup]
        save_models(cfg)
        self._send_json({"ok": True, "failover": fo})
        return

    def _h_post_master_key(self, ctx):
        data = ctx.data
        new_key = (data.get("master_key") or "").strip()
        if not new_key:
            self._send_json({"error": "Missing master_key"}, 400)
            return
        # 检查是否已有加密凭据——更换主密钥会让旧密文无法解密
        creds = load_creds()
        has_encrypted = False
        for name, raw in creds.items():
            if isinstance(raw, str):
                raw = [raw]
            if isinstance(raw, list):
                for r in raw:
                    if isinstance(r, str) and r.startswith("enc:"):
                        has_encrypted = True
                        break
            if has_encrypted:
                break
        if has_encrypted and not data.get("confirm"):
            self._send_json({
                "error": "检测到已有加密凭据，更换主密钥会导致旧密文无法解密",
                "need_confirm": True,
            }, 409)
            return
        # 写入文件
        with _config_lock:
            atomic_write_json(MASTER_KEY_FILE, {"master_key": new_key})
        # 限制权限（Windows 上 chmod 无效，仅作参考）
        try:
            os.chmod(MASTER_KEY_FILE, 0o600)
        except Exception:
            pass
        self._send_json({"ok": True, "masked": new_key[:4] + "***" + new_key[-2:] if len(new_key) > 6 else "***"})
        return

    def _h_post_model_default(self, ctx):
        data = ctx.data
        model_type = data.get("type")
        profile_name = data.get("profile")
        if model_type in ("image", "video", "llm", "vision", "tts") and profile_name:
            cfg = load_models()
            cfg.setdefault("defaults", {})
            cfg["defaults"][f"{model_type}_profile"] = profile_name
            save_models(cfg)
            self._send_json({"ok": True, "type": model_type, "profile": profile_name})
        else:
            self._send_json({"error": "Invalid parameters"}, 400)
        return

    def _h_post_model_profile(self, ctx):
        data = ctx.data
        name = (data.get("name") or "").strip()
        family = (data.get("family") or "").strip()
        label = (data.get("label") or "").strip()
        if not name or not family:
            self._send_json({"error": "name 与 family 必填"}, 400)
            return
        if not _mf.get_family(family):
            self._send_json({"error": "未知的协议族: %s" % family}, 400)
            return
        overrides = {
            "api_base": (data.get("api_base") or "").strip(),
            "env_key": (data.get("env_key") or "").strip() or None,
        }
        for cap in ("llm", "image", "video"):
            cv = data.get(cap) or {}
            if isinstance(cv, dict) and (cv.get("endpoint") or cv.get("model_id")):
                overrides[cap] = {
                    "endpoint": (cv.get("endpoint") or "").strip(),
                    "model_id": (cv.get("model_id") or "").strip(),
                }
        try:
            prof = _mf.build_profile_from_family(family, name, label, overrides)
        except Exception as e:
            self._send_json({"error": "构建 profile 失败: %s" % e}, 400)
            return
        cfg = load_models()
        cfg.setdefault("profiles", {})
        cfg["profiles"][name] = prof
        # 同步写入 credentials 空位（若该 profile 已有 key 则保留）
        creds = load_creds()
        if name not in creds:
            creds[name] = ""
            save_creds(creds)
        save_models(cfg)
        self._send_json({"ok": True, "name": name, "profile": prof})
        return

    def _h_post_models_apibase(self, ctx):
        data = ctx.data
        name = (data.get("profile") or "").strip()
        if not name:
            self._send_json({"error": "profile 必填"}, 400)
            return
        api_base = (data.get("api_base") or "").strip()
        cfg = load_models()
        profiles = cfg.get("profiles") or {}
        if name not in profiles:
            self._send_json({"error": "未知的 profile: %s" % name}, 404)
            return
        # 仅修改该模型的 API Base（留空则清空，回落协议族默认地址）。
        # 不动该 profile 的其它配置（key、能力、标签等）。
        profiles[name]["api_base"] = api_base
        save_models(cfg)
        self._send_json({"ok": True, "profile": name, "api_base": api_base})
        return

    def _h_post_models_enabled(self, ctx):
        data = ctx.data
        name = (data.get("profile") or "").strip()
        if not name:
            self._send_json({"error": "profile 必填"}, 400)
            return
        enabled = bool(data.get("enabled", True))
        cfg = load_models()
        profiles = cfg.get("profiles") or {}
        if name not in profiles:
            self._send_json({"error": "未知的 profile: %s" % name}, 404)
            return
        # 停用的模型不参与任何生成链路（creds.py 的 get_fallback_chain /
        # profile_usable 已强制过滤）；这里只负责持久化该开关。
        profiles[name]["enabled"] = enabled
        save_models(cfg)
        self._send_json({"ok": True, "profile": name, "enabled": enabled})
        return

    def _h_post_models_probe(self, ctx):
        data = ctx.data
        # 轻量连通探测：只 GET api_base（3s 超时），不真发生成请求——
        # 能力表里逐行点「探测」用；真出图的连通测试走 /api/models/test。
        profile_name = (data.get("profile") or "").strip()
        cfg = load_models()
        profiles = cfg.get("profiles", {})
        if not profile_name or profile_name not in profiles:
            self._send_json({"error": "Profile not found"}, 404)
            return
        p = profiles[profile_name]
        base = (p.get("api_base") or "").rstrip("/")
        if not base:
            self._send_json({"error": "Profile missing api_base"}, 400)
            return
        import time as _t
        import urllib.request as _ur
        t0 = _t.time()
        ok = False
        detail = ""
        try:
            req = _ur.Request(base, method="GET")
            with _ur.urlopen(req, timeout=3) as _r:
                ok = True
                detail = "HTTP %d" % _r.status
        except Exception as e:
            detail = str(e)[:120]
        self._send_json({
            "ok": ok, "profile": profile_name, "api_base": base,
            "latency_ms": int((_t.time() - t0) * 1000), "detail": detail,
        })
        return

    def _h_post_models_test(self, ctx):
        data = ctx.data
        model_type = data.get("type", "image")
        profile_name = data.get("profile")
        model = None
        if profile_name:
            model = get_model_by_profile(profile_name, model_type)
        if model is None:
            model = get_model(model_type)
        if not model:
            self._send_json({"error": "Model not configured"}, 404)
            return
        if not model["api_key_set"]:
            self._send_json({"error": "API Key not set", "model": model})
            return
        try:
            import urllib.request
            base = model["api_base"].rstrip("/")
            endpoint = model["endpoint"].lstrip("/")
            url = f"{base}/{endpoint}"
            if model_type == "image":
                payload = json.dumps({
                    "model": model["model_id"],
                    "prompt": "test",
                    "size": "1024x1024",
                    "n": 1,
                }).encode()
            elif model_type == "llm":
                # 对话模型用极短的一次提问做连通性测试（比图片便宜得多）
                payload = json.dumps({
                    "model": model["model_id"],
                    "messages": [{"role": "user", "content": "say OK"}],
                    "max_tokens": 8,
                }).encode()
            else:
                payload = None
            if payload is None:
                self._send_json({"ok": True, "model": model, "note": "视频模型暂无轻量测试端点，跳过实际请求"})
                return
            req = urllib.request.Request(
                url, data=payload,
                headers={"Authorization": f"Bearer {model['api_key']}", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read())
                # 回包里不要带明文 key：get_model 会返回真实密钥，这里脱敏后再返回
                safe_model = dict(model)
                safe_model["api_key"] = mask_key(model.get("api_key", ""))
                self._send_json({"ok": True, "model": safe_model, "status": resp.status,
                                 "result": str(result)[:200]})
        except Exception as e:
            self._send_json({"ok": False, "model": model, "error": str(e)[:300]})
        return

    def _h_post_skill_restore(self, ctx):
        data, m = ctx.data, ctx.m
        name = m.group(1)
        md = SKILLS_DIR / name / "SKILL.md"
        rel = data.get("snapshot") or ""
        snap = (SKILLS_DIR / name / rel).resolve()
        # 防路径穿越：必须在 .snapshots 目录内且是 .md
        if (md.parent / ".snapshots") not in snap.parents or snap.suffix != ".md" or not snap.is_file():
            self._send_json({"error": "无效的快照路径"}, 400)
            return
        # 恢复前也快照当前版本，防误恢复
        snapdir = md.parent / ".snapshots"
        ts = time.strftime("%Y%m%d-%H%M%S")
        cur_snap = snapdir / f"SKILL-{ts}-pre-restore.md"
        shutil.copy2(md, cur_snap)
        shutil.copy2(snap, md)
        self._send_json({"ok": True, "restored": snap.name, "backup": cur_snap.name})
        return

    def _h_post_skill_save(self, ctx):
        data, m = ctx.data, ctx.m
        # ── SKILL.md 保存 / 快照恢复 ──────────────────────
        name = m.group(1)
        md = SKILLS_DIR / name / "SKILL.md"
        content = data.get("content")
        if not md.is_file():
            self._send_json({"error": f"SKILL.md 不存在: {name}"}, 404)
            return
        if not isinstance(content, str):
            self._send_json({"error": "缺少 content 字段"}, 400)
            return
        # 写入前自动快照（保留最近 20 份）
        snapdir = md.parent / ".snapshots"
        snapdir.mkdir(exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        snap = snapdir / f"SKILL-{ts}.md"
        n = 1
        while snap.exists():
            snap = snapdir / f"SKILL-{ts}-{n}.md"
            n += 1
        shutil.copy2(md, snap)
        olds = sorted(snapdir.glob("SKILL-*.md"), key=lambda p: p.stat().st_mtime)
        for f in olds[:-20]:
            _safe_unlink(f)   # 快照删不掉就留着，最多多占一点磁盘
        md.write_text(content, encoding="utf-8", newline="\n")
        self._send_json({"ok": True, "saved": str(md.relative_to(PROJECT_ROOT)),
                         "snapshot": snap.name})
        return
