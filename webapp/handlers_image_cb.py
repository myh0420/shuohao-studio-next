"""handlers_image_cb.py — 图片异步生成回调 mixin（P7 动态注入，避免循环导入）。

两条路由：
  POST /api/image-callback      网关出图完成后推结果（Authorization: Bearer <token>）
  GET  /api/image-task/<task_id> 轮询兜底（网关回调打不到时也能拉到结果）

落盘约定（与 scripts/provider_gen.py、webapp/pipeline_steps.py 三处必须一致）：
  * task_id          = <run_id>@<asset_id>，由调用方生成、网关只回传
  * 图片落盘         = output/<run_id>/scene-props/<asset_id>.png（原子写）
  * 异步记录         = output/<run_id>/.img-async/<task_id>.json
                       provider_gen 写 submitted → 本模块改成 done/failed
  * ③b 的收口（等全部 done/failed 再放行下一步）在 pipeline_steps.py 里做，
    本模块只负责「收到就落盘并把记录改成终态」，不碰 jobs / steps，
    避免跨进程改步骤状态引发双写入方抢写。
"""
import base64
import os
import sys
import tempfile
import time
from pathlib import Path

_WEBAPP_DIR = Path(__file__).parent.resolve()
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

import img_cb


class ImageCallback_Mixin:
    # ── 内部工具 ──────────────────────────────────────
    def _icb_authed(self, task_id):
        """校验 Authorization: Bearer <token>。"""
        try:
            hdr = self.headers.get("Authorization") or ""
        except Exception:
            hdr = ""
        tok = hdr[7:].strip() if hdr.lower().startswith("bearer ") else ""
        return img_cb.verify_token(img_cb.get_key(), tok, task_id)

    # 注意：这里必须是**实例方法**（带 self），不能用 @staticmethod ——
    # 注入走 setattr(Handler, name, getattr(mixin, name))，staticmethod 取出来是裸函数，
    # 挂到类上会变成普通方法，调用时 self 顶掉第一个实参 → TypeError（selftest 抓到）。
    def _icb_png_bytes(self, data):
        """从回调 body 取图片字节。

        顺序：`image_b64` → `images[0].b64` → `saved[].local_path` / `images[].local_path` 读本地文件。
        最后这条是网关契约 §2.4 的降级分支：`max_inline_bytes` 超限时网关剥掉 b64、
        只给 local_path（本机同盘场景可用）。不接这条会被误判成「回调无图」。
        """
        b64 = data.get("image_b64")
        if not b64:
            imgs = data.get("images")
            if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
                b64 = imgs[0].get("b64") or imgs[0].get("image_b64")
        if b64:
            raw = str(b64).strip()
            if raw.startswith("data:") and "," in raw:
                raw = raw.split(",", 1)[1]
            return base64.b64decode(raw)
        # 降级：只有本地路径（网关与本机同盘）
        cands = []
        for s in (data.get("saved") or []):
            if isinstance(s, dict):
                cands.append(s.get("local_path") or s.get("file"))
        for i in (data.get("images") or []):
            if isinstance(i, dict):
                cands.append(i.get("local_path"))
        for c in cands:
            try:
                p = Path(str(c))
                if p.is_file() and p.stat().st_size > 0:
                    return p.read_bytes()
            except Exception:
                continue
        raise ValueError("回调未携带图片数据（image_b64 / images[].b64 / local_path 均为空）")

    def _icb_dest(self, run_dir, asset_id, rec):
        """决定这张图写哪个文件。

        优先用 provider_gen 登记的单张目标路径（记录里的 `dest`）：⑥十视图单格、
        ⑧关键帧这类**目标文件路径各不相同**的图，靠 asset_id 猜不出来。
        dest 必须落在本 run 目录内（防越权写任意路径）；没有 dest 时退回
        `scene-props/<asset_id>.png`（③b 场景/道具的老口径，兼容旧记录）。
        """
        raw = str((rec or {}).get("dest") or "").strip()
        if raw:
            try:
                p = Path(raw).resolve()
                p.relative_to(Path(run_dir).resolve())
                return p
            except Exception:
                return None
        return Path(run_dir) / "scene-props" / ("%s.png" % asset_id)

    def _icb_write_atomic(self, dest, data):
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".img-", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, dest)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ── POST /api/image-callback ──────────────────────
    def _h_post_image_callback(self, ctx):
        import json as _json

        data = ctx.data if isinstance(ctx.data, dict) else {}
        if not data:
            try:
                data = _json.loads((ctx.body or b"{}").decode("utf-8"))
            except Exception:
                data = {}
        task_id = str(data.get("task_id") or "").strip()
        if not task_id:
            return self._send_json({"error": "缺少 task_id"}, 400)

        if not self._icb_authed(task_id):
            # 不落盘、不建记录：token 不对一律当伪造
            return self._send_json({"error": "鉴权失败"}, 401)

        run_id, asset_id = img_cb.split_task_id(task_id)
        if not run_id:
            return self._send_json({"error": "task_id 格式非法（应为 <run_id>@<asset_id>）"}, 400)
        run_dir = img_cb.run_dir_for(run_id)
        if run_dir is None:
            return self._send_json({"error": "task_id 指向的 run 目录非法"}, 400)

        status = str(data.get("status") or "").strip().lower()
        ok = status in ("succeeded", "ok", "success", "done")
        rec = img_cb.read_record(run_dir, task_id) or {
            "task_id": task_id, "asset_id": asset_id, "run_id": run_id,
            "submitted_at": time.time(), "source": "callback-unregistered",
        }

        # 幂等：已是终态直接回 2xx，网关那侧就会标 pushed 不再重推
        if rec.get("status") in ("done", "failed"):
            return self._send_json({"ok": True, "task_id": task_id,
                                    "status": rec.get("status"), "idempotent": True})

        dest = self._icb_dest(run_dir, asset_id, rec)
        if dest is None:
            return self._send_json({"error": "回调目标路径非法（dest 越出 run 目录）"}, 400)
        now = time.time()

        if not ok:
            rec.update({"status": "failed", "finished_at": now,
                        "error": str(data.get("error") or status or "网关回调失败")[:600]})
            try:
                img_cb.write_record(run_dir, rec)
            except Exception:
                pass
            return self._send_json({"ok": True, "task_id": task_id, "status": "failed"})

        try:
            png = self._icb_png_bytes(data)
            if len(png) < 128:
                raise ValueError("图片数据过短（%d 字节），疑似空响应" % len(png))
            if dest.exists():
                # 同步路径已落过同一张（双通道竞态）：保留先到的，不覆盖
                rec.update({"status": "done", "finished_at": now,
                            "bytes": dest.stat().st_size, "note": "already-on-disk"})
                img_cb.write_record(run_dir, rec)
                return self._send_json({"ok": True, "task_id": task_id,
                                        "status": "done", "idempotent": True})
            self._icb_write_atomic(dest, png)
        except Exception as e:
            rec.update({"status": "failed", "finished_at": now,
                        "error": ("落盘失败：%s" % str(e))[:600]})
            try:
                img_cb.write_record(run_dir, rec)
            except Exception:
                pass
            return self._send_json({"error": "落盘失败：%s" % str(e)[:300]}, 500)

        rec.update({"status": "done", "finished_at": now, "bytes": len(png),
                    "path": str(dest), "cost_sec": data.get("cost_sec")})
        try:
            img_cb.write_record(run_dir, rec)
        except Exception:
            pass
        return self._send_json({"ok": True, "task_id": task_id, "status": "done",
                                "bytes": len(png)})

    # ── GET /api/image-task/<task_id> ─────────────────
    def _h_get_image_task(self, ctx):
        task_id = str(ctx.path[len(img_cb.POLL_PATH_PREFIX):] or "").strip()
        run_id, asset_id = img_cb.split_task_id(task_id)
        if not run_id:
            return self._send_json({"error": "task_id 格式非法"}, 400)
        run_dir = img_cb.run_dir_for(run_id)
        if run_dir is None:
            return self._send_json({"error": "task_id 指向的 run 目录非法"}, 400)

        rec = img_cb.read_record(run_dir, task_id)
        if rec is None:
            # 记录可能还没由 provider_gen 写出（刚提交就查）：用落盘文件兜底判定
            dest = Path(run_dir) / "scene-props" / ("%s.png" % asset_id)
            if dest.exists():
                return self._send_json({"ok": True, "task_id": task_id,
                                        "status": "done", "bytes": dest.stat().st_size})
            return self._send_json({"ok": True, "task_id": task_id, "status": "unknown"}, 200)
        rec.pop("_path", None)
        # 记录说 submitted 但文件已在（回调刚写完、记录还没来得及刷新）：如实报 done
        if rec.get("status") not in ("done", "failed"):
            d = self._icb_dest(run_dir, asset_id, rec)
            if d is not None and d.exists():
                rec["status"] = "done"
                rec["bytes"] = d.stat().st_size
        return self._send_json({"ok": True, "task": rec})
