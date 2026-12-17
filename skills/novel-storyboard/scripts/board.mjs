#!/usr/bin/env node
/**
 * board.mjs —— 分镜硬校验 + 单文件离线「导演看板」（零依赖，只用 Node 标准库）。
 *
 * 借鉴 omniailab-canvas-director 的两件事：
 *   1. 分镜 JSON 的四类硬校验（重复镜号 / 缺失引用 / 时长合计 / 前后镜出入点）；
 *   2. `board.html` 一页看板：左列逐镜时间码，右列情绪曲线 + 首帧/运动提示词 + 复制。
 * 与本项目已有的 22 道质量门不重复：那套门查的是「分镜内容合不合规范」，
 * 这里的四类是**结构性错误**——出现了下游一定跑不对，且不由模型自由裁量。
 *
 * 用法：
 *   node board.mjs check  <storyboard.json> [--script s.json] [--cast cast.json]
 *                          [--art art.json] [--cast-dir <run/cast>] [--json]
 *   node board.mjs render <storyboard.json> [out.html] [--script …] [--art …] [--cast …]
 *                          [--frames <run/frames>] [--title 名称]
 *   node board.mjs <storyboard.json> [out.html]        # 先查后渲，有硬错误退出码 1
 *
 * 退出码：0 = 无硬错误；1 = 有硬错误；2 = 用法/读文件失败。
 */

import fs from 'node:fs';
import path from 'node:path';

const SIZE_ZH = {
  'extreme-wide': '大远景', wide: '全景', medium: '中景',
  close: '特写', 'extreme-close': '大特写',
};
// 情绪/紧张度权重：景别越近压迫感越强（画看板的情绪曲线用，不参与硬校验）
const SIZE_INTENSITY = {
  'extreme-wide': 0.25, wide: 0.4, medium: 0.6, close: 0.85, 'extreme-close': 1,
};
const R1 = (n) => Math.round(Number(n) * 100) / 100;
// 表演层必须写「摄像机拍得到」的东西；只写情绪词等于没写。
const OBSERVABLE = /(眼|眼神|目光|视线|眉|嘴|唇|嘴角|下颌|下巴|喉|呼吸|胸口|肩|背|手|指|指节|拳|腿|膝|脚|步|头|颈|汗|颤|抖|咬|咽|吞|瞳孔|鼻翼|眼角|额头|青筋|脊|腰|绷紧|放松|蜷|贴|退|俯|侧)/;
const LABEL_ONLY = /^(愤怒|悲伤|害怕|恐惧|开心|喜悦|紧张|焦虑|惊讶|震惊|痛苦|绝望|兴奋|无奈|压抑|冷漠|平静|不甘|委屈|愧疚|厌恶|纠结|崩溃|克制|隐忍|愤怒中|悲伤中|激动|难过|高兴|生气)+$/;
const esc = (s) => String(s ?? '')
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const readJson = (p, what) => {
  try {
    return JSON.parse(fs.readFileSync(p, 'utf8'));
  } catch (e) {
    const err = new Error(`读不到${what}：${p}（${e.message}）`);
    err.usage = true;
    throw err;
  }
};

/* ------------------------------------------------------------------ */
/* 参数                                                                */
/* ------------------------------------------------------------------ */

function parseArgs(argv) {
  const out = { _: [], opts: {} };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (!a.startsWith('--')) {
      out._.push(a);
      continue;
    }
    const key = a.slice(2);
    const next = argv[i + 1];
    if (next === undefined || next.startsWith('--')) out.opts[key] = true;
    else {
      out.opts[key] = next;
      i += 1;
    }
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* 读数：把 board 摊平成「段 → 镜（含派生出入点）」                     */
/* ------------------------------------------------------------------ */

const cutSeconds = (c) => {
  const n = Number(c?.seconds);
  return Number.isFinite(n) && n > 0 ? n : 0;
};

export function flattenBoard(board, { script = null, cast = null, art = null } = {}) {
  const castById = new Map();
  for (const c of cast?.characters ?? []) if (c?.id) castById.set(String(c.id), c);
  const artScenes = Array.isArray(art?.scenes) ? art.scenes : [];
  const artProps = new Map();
  for (const p of art?.props ?? []) if (p?.id) artProps.set(String(p.id), p);
  const scriptEp = new Map();
  for (const e of script?.episodes ?? []) scriptEp.set(Number(e?.ep), e);

  const episodes = [];
  for (const ep of board?.episodes ?? []) {
    const epNo = Number(ep?.ep);
    const se = scriptEp.get(epNo) ?? null;
    let t = 0;
    const segments = [];
    for (const seg of ep?.segments ?? []) {
      const cuts = [];
      let cursor = 0;
      (seg?.cuts ?? []).forEach((cut, ci) => {
        const sec = cutSeconds(cut);
        const inT = cursor;
        const outT = cursor + sec;
        cursor = outT;
        // 台词：按 beats 区间去剧本 flow 里取（flow 是 1 基节拍表）
        const lines = [];
        const [from, to] = Array.isArray(cut?.beats) ? cut.beats : [];
        if (se && Number.isInteger(from) && Number.isInteger(to) && from >= 1) {
          const scene = (se.scenes ?? [])[Number(cut?.sceneIndex ?? seg?.sceneIndex) - 1];
          const flow = Array.isArray(scene?.flow) ? scene.flow : [];
          for (let b = from; b <= Math.min(to, flow.length); b += 1) {
            const beat = flow[b - 1];
            if (beat?.line) lines.push({ speaker: beat.speaker ?? '', text: beat.line });
          }
        }
        cuts.push({
          no: ci + 1,
          shotNo: cut?.shotNo ?? cut?.no ?? cut?.shotNumber ?? null,
          seconds: sec,
          in: R1(inT),
          out: R1(outT),
          size: cut?.size ?? '',
          sizeZh: SIZE_ZH[cut?.size] ?? cut?.size ?? '',
          camera: cut?.camera ?? '',
          characters: Array.isArray(cut?.characters) ? cut.characters.map(String) : [],
          props: Array.isArray(cut?.props) ? cut.props.map(String) : [],
          sceneId: cut?.sceneId ?? seg?.sceneId ?? '',
          beats: Array.isArray(cut?.beats) ? cut.beats : [],
          shot: cut?.shot ?? '',
          frame: cut?.frame ?? '',
          acting: cut?.acting ?? '',
          emotion: cut?.emotion ?? '',
          lens: cut?.lens ?? '',
          cameraPosition: cut?.cameraPosition ?? '',
          composition: cut?.composition ?? '',
          eyeline: cut?.eyeline ?? '',
          focus: cut?.focus ?? '',
          stability: cut?.stability ?? '',
          note: cut?.note ?? '',
          lines,
        });
      });
      const startAt = t;
      t += cuts.reduce((n, c) => n + c.seconds, 0);
      const scene = artScenes[Number(seg?.sceneIndex) - 1] ?? null;
      segments.push({
        id: seg?.id ?? '',
        sceneIndex: Number(seg?.sceneIndex) || 0,
        sceneId: seg?.sceneId ?? scene?.id ?? '',
        sceneName: scene?.name ?? '',
        blocking: seg?.blocking ?? '',
        soundscape: seg?.soundscape ?? '',
        music: seg?.music ?? '',
        seconds: R1(t - startAt),
        startAt: R1(startAt),
        endAt: R1(t),
        explicitSeconds: Number.isFinite(Number(seg?.seconds)) ? Number(seg.seconds) : null,
        firstFrame: seg?.agnesFirstFramePrompt ?? '',
        motion: seg?.agnesMotionPrompt ?? '',
        full: seg?.agnesPrompt ?? '',
        h3: seg?.h3Prompt ?? '',
        cuts,
      });
    }
    episodes.push({
      ep: epNo,
      targetSeconds: Number(se?.targetSeconds) || 0,
      seconds: R1(t),
      segments,
    });
  }
  return { episodes, castById, artScenes, artProps, scriptEp };
}

/* ------------------------------------------------------------------ */
/* 四类硬校验                                                          */
/* ------------------------------------------------------------------ */

export function checkBoard(board, opts = {}) {
  const flat = flattenBoard(board, opts);
  const errors = [];
  const warns = [];
  const add = (list, code, detail) => list.push({ code, detail });

  // ① 重复镜号：段号全局唯一；cut 显式写了 shotNo/no 时必须唯一且递增
  const segIds = new Map();
  for (const ep of flat.episodes) {
    for (const seg of ep.segments) {
      if (!seg.id) add(errors, 'dup-shot', `E${String(ep.ep).padStart(2, '0')} 有段缺 id`);
      if (segIds.has(seg.id)) {
        add(errors, 'dup-shot', `段号「${seg.id}」重复（先出现于 E${String(segIds.get(seg.id)).padStart(2, '0')}）`);
      } else segIds.set(seg.id, ep.ep);
    }
    const explicit = [];
    for (const seg of ep.segments) {
      for (const c of seg.cuts) {
        if (c.shotNo !== null && c.shotNo !== undefined && c.shotNo !== '') explicit.push({ no: c.shotNo, at: `${seg.id}#${c.no}` });
      }
    }
    if (explicit.length) {
      const seen = new Map();
      explicit.forEach(({ no, at }, i) => {
        const key = String(no);
        if (seen.has(key)) add(errors, 'dup-shot', `第 ${ep.ep} 集镜号 ${no} 重复：${seen.get(key)} 与 ${at}`);
        else seen.set(key, at);
        const prev = explicit[i - 1];
        if (prev && Number(no) <= Number(prev.no)) {
          add(errors, 'dup-shot', `第 ${ep.ep} 集镜号不递增：${prev.at}=${prev.no} → ${at}=${no}`);
        }
      });
    }
  }

  // ② 缺失引用：场景/人物/道具在资产表里必须找得到；给了 cast-dir 还要有定妆图
  for (const ep of flat.episodes) {
    for (const seg of ep.segments) {
      if (!seg.sceneIndex) add(errors, 'missing-ref', `${seg.id} 缺 sceneIndex`);
      if (flat.artScenes.length) {
        const scene = flat.artScenes[seg.sceneIndex - 1];
        if (!scene) add(errors, 'missing-ref', `${seg.id} 的 sceneIndex=${seg.sceneIndex} 在 art.json 里不存在`);
        else if (seg.sceneId && scene.id && seg.sceneId !== scene.id) {
          add(errors, 'missing-ref', `${seg.id} 的 sceneId「${seg.sceneId}」与 art.json 第 ${seg.sceneIndex} 场「${scene.id}」不一致`);
        }
      }
      const seenChars = new Set();
      for (const c of seg.cuts) {
        if (!c.sceneId) add(errors, 'missing-ref', `${seg.id}#${c.no} 缺 sceneId`);
        for (const id of c.characters) {
          if (id === 'VO') continue;
          seenChars.add(id);
          if (flat.castById.size && !flat.castById.has(id)) {
            add(errors, 'missing-ref', `${seg.id}#${c.no} 的 ${id} 不在 cast.json 里`);
          }
        }
        for (const id of c.props) {
          if (flat.artProps.size && !flat.artProps.has(id)) {
            add(errors, 'missing-ref', `${seg.id}#${c.no} 的道具 ${id} 不在 art.json 里`);
          }
        }
      }
      if (opts.castDir && seenChars.size) {
        for (const id of seenChars) {
          const name = flat.castById.get(id)?.name || id;
          const dirs = [path.join(opts.castDir, name, 'default'), path.join(opts.castDir, name)];
          const hit = dirs.some((d) => {
            try {
              return fs.readdirSync(d).some((f) => /^front-full.*\.png$/i.test(f));
            } catch {
              return false;
            }
          });
          if (!hit) add(errors, 'missing-ref', `${seg.id} 用的 ${id}（${name}）没有 front-full 定妆图，⑨ 会缺参考图`);
        }
      }
    }
  }

  // ③ 时长合计：段内各切之和 = 段时长；有显式 seconds 时必须一致；整集合计对齐剧本目标
  for (const ep of flat.episodes) {
    for (const seg of ep.segments) {
      let sum = 0;
      seg.cuts.forEach((c) => {
        if (!(c.seconds > 0)) add(errors, 'duration', `${seg.id}#${c.no} 的 seconds 不是正数（${c.seconds}）`);
        sum += c.seconds;
      });
      if (!seg.cuts.length) add(errors, 'duration', `${seg.id} 没有任何分镜`);
      if (seg.explicitSeconds != null && Math.abs(seg.explicitSeconds - sum) > 0.011) {
        add(errors, 'duration', `${seg.id} 声明 ${seg.explicitSeconds} 秒，但 ${seg.cuts.length} 个分镜合计 ${R1(sum)} 秒`);
      }
    }
    if (ep.targetSeconds > 0) {
      const tol = Number(opts.tolerance ?? 0.15) || 0.15;
      const lo = ep.targetSeconds * (1 - tol);
      const hi = ep.targetSeconds * (1 + tol);
      if (ep.seconds < lo || ep.seconds > hi) {
        add(errors, 'duration', `第 ${ep.ep} 集合计 ${ep.seconds} 秒，超出剧本目标 ${ep.targetSeconds} 秒 ±${Math.round(tol * 100)}%`);
      }
    }
  }

  // ④ 前后镜出入点：时间码必须首尾相接；写了显式 in/out 的以显式为准做对账
  for (const ep of flat.episodes) {
    let cursor = 0;
    for (const seg of ep.segments) {
      if (Math.abs(seg.startAt - cursor) > 0.011) {
        add(errors, 'in-out', `${seg.id} 起点 ${seg.startAt}s 与上一段出点 ${R1(cursor)}s 不连续`);
      }
      const rawSeg = board?.episodes?.find((e) => Number(e?.ep) === ep.ep)
        ?.segments?.find((s) => s?.id === seg.id);
      let prev = null;
      seg.cuts.forEach((c) => {
        const rawCut = rawSeg?.cuts?.[c.no - 1];
        const hasIn = Number.isFinite(Number(rawCut?.in));
        const hasOut = Number.isFinite(Number(rawCut?.out));
        if (hasIn && Math.abs(Number(rawCut.in) - c.in) > 0.011) {
          add(errors, 'in-out', `${seg.id}#${c.no} 写的入点 ${rawCut.in}s 与前面分镜秒数累计 ${c.in}s 不符`);
        }
        if (hasOut && Math.abs(Number(rawCut.out) - c.out) > 0.011) {
          add(errors, 'in-out', `${seg.id}#${c.no} 写的出点 ${rawCut.out}s 与入点+时长 ${c.out}s 不符`);
        }
        if (prev && Math.abs(c.in - prev.out) > 0.011) {
          add(errors, 'in-out', `${seg.id}#${c.no} 入点 ${c.in}s 与上一镜出点 ${prev.out}s 不相接`);
        }
        if (c.out > seg.endAt + 0.011) {
          add(errors, 'in-out', `${seg.id}#${c.no} 出点 ${c.out}s 越出本段 ${seg.endAt}s`);
        }
        if (prev && prev.sceneId && c.sceneId && prev.sceneId !== c.sceneId) {
          add(errors, 'in-out', `${seg.id}#${c.no} 从 ${prev.sceneId} 跳到 ${c.sceneId}——换场必须换段`);
        }
        prev = c;
      });
      cursor = seg.endAt;
    }
  }

  // ⑤ 表演/情绪层（borrowed from omniailab-ai-director 的 ACTING/EMOTION）：
  // 有就必须可观察、不写标签、不带角色名；没写只告警（旧分镜与模型漏写不该阻断出片）。
  const names = new Set();
  for (const c of flat.castById.values()) {
    if (c?.name) names.add(String(c.name));
  }
  for (const ep of flat.episodes) {
    for (const seg of ep.segments) {
      const rawSeg = board?.episodes?.find((e) => Number(e?.ep) === ep.ep)
        ?.segments?.find((s) => s?.id === seg.id);
      seg.cuts.forEach((c) => {
        const raw = rawSeg?.cuts?.[c.no - 1] ?? {};
        const acting = String(raw.acting ?? '').trim();
        const emotion = String(raw.emotion ?? '').trim();
        const at = `${seg.id}#${c.no}`;
        if (!acting && !emotion) {
          add(warns, 'acting-emotion', `${at} 没有表演/情绪层（旧分镜或模型漏写）`);
          return;
        }
        if (acting) {
          if (acting.length > 120) add(errors, 'acting-emotion', `${at} 的表演 ${acting.length} 字，超过 120 字（提示词会被稀释）`);
          if (!OBSERVABLE.test(acting)) {
            add(errors, 'acting-emotion', `${at} 的表演没有可观察细节（眼/呼吸/手指/肩背/步伐…一个都没有）`);
          }
          if (LABEL_ONLY.test(acting.replace(/[，。、！？…；;,.!?\s]/g, ''))) {
            add(errors, 'acting-emotion', `${at} 的表演只写了情绪标签「${acting}」`);
          }
          for (const n of names) {
            if (acting.includes(n)) add(errors, 'acting-emotion', `${at} 的表演出现角色名「${n}」（视频提示词禁人名）`);
          }
        }
        if (emotion) {
          if (emotion.length > 80) add(errors, 'acting-emotion', `${at} 的情绪 ${emotion.length} 字，超过 80 字`);
          for (const n of names) {
            if (emotion.includes(n)) add(errors, 'acting-emotion', `${at} 的情绪出现角色名「${n}」（视频提示词禁人名）`);
          }
        }
      });
    }
  }

  const stats = {
    episodes: flat.episodes.length,
    segments: flat.episodes.reduce((n, e) => n + e.segments.length, 0),
    cuts: flat.episodes.reduce((n, e) => n + e.segments.reduce((m, s) => m + s.cuts.length, 0), 0),
    seconds: R1(flat.episodes.reduce((n, e) => n + e.seconds, 0)),
    errors: errors.length,
    warns: warns.length,
  };
  return { errors, warns, stats, flat };
}

const LABELS = {
  'dup-shot': '重复镜号',
  'missing-ref': '缺失引用',
  duration: '时长合计',
  'in-out': '前后镜出入点',
  'acting-emotion': '表演/情绪层',
};

export function formatReport(res) {
  const lines = [];
  const ok = res.errors.length === 0;
  lines.push(`分镜硬校验：${ok ? '通过' : '未通过'}（${res.stats.episodes} 集 / ${res.stats.segments} 段 / ${res.stats.cuts} 镜 / ${res.stats.seconds} 秒）`);
  for (const code of Object.keys(LABELS)) {
    const errs = res.errors.filter((e) => e.code === code);
    const wrn = res.warns.filter((e) => e.code === code);
    lines.push(`${errs.length ? '✗' : '✓'} ${LABELS[code]}：${errs.length ? `${errs.length} 项` : '通过'}${wrn.length ? `（另有 ${wrn.length} 条告警）` : ''}`);
    for (const e of errs.slice(0, 12)) lines.push(`   - ${e.detail}`);
    if (errs.length > 12) lines.push(`   - …另有 ${errs.length - 12} 项`);
  }
  if (res.warns.length) {
    lines.push('告警（不阻断）：');
    for (const w of res.warns.slice(0, 12)) lines.push(`   · ${w.detail}`);
  }
  return lines.join('\n');
}

/* ------------------------------------------------------------------ */
/* 看板 HTML                                                           */
/* ------------------------------------------------------------------ */

function framesFor(framesDir, segId, count, htmlDir) {
  if (!framesDir) return [];
  const out = [];
  const ep = segId.includes('-') ? segId.split('-')[0] : '';
  for (let k = 1; k <= count; k += 1) {
    const cands = [
      path.join(framesDir, ep, `${segId}-c${k}.png`),
      path.join(framesDir, segId, `f${k}.png`),
    ];
    const hit = cands.find((p) => fs.existsSync(p));
    if (!hit) {
      out.push(null);
      continue;
    }
    const thumb = hit.replace(/\.png$/i, '_thumb.webp');
    const src = fs.existsSync(thumb) ? thumb : hit;
    const rel = (p) => path.relative(htmlDir, p).split(path.sep).join('/');
    out.push({ src: rel(src), full: rel(hit) });
  }
  return out;
}

function readRunState(boardPath) {
  // 看板旁边如果躺着 ⑦ 的产物（画风锁 / 变更集），就在页头把它们标出来。
  // 只读不写、缺文件就静默跳过：board.mjs 仍可脱离 webapp 单独用。
  const dir = path.dirname(path.resolve(boardPath));
  const out = {};
  const rj = (name) => {
    try { return JSON.parse(fs.readFileSync(path.join(dir, name), 'utf8')); } catch { return null; }
  };
  const lock = rj('style-lock.json');
  if (lock && lock.sig) {
    out.styleLock = { genre: lock.genre || '', look: lock.look || '', aspect: lock.aspectRatio || '' };
  }
  const stale = rj('style-stale.json');
  if (stale && !stale.handled_at) {
    out.styleStale = { from: stale.from || {}, to: stale.to || {} };
  }
  const cs = rj('change-set.json');
  if (cs) {
    out.changeSet = {
      changed: (cs.added || []).length + (cs.changed || []).length,
      added: (cs.added || []).length,
      edited: (cs.changed || []).length,
      removed: (cs.removed || []).length,
      total: cs.total || 0,
      first: !!cs.first,
      at: cs.generated_at || '',
    };
  }
  return Object.keys(out).length ? out : null;
}

function buildData(res, { framesDir, htmlDir, title, source, run }) {
  return {
    title: title || source || '分镜看板',
    stats: res.stats,
    errors: res.errors,
    warns: res.warns,
    run: run || null,
    episodes: res.flat.episodes.map((ep) => ({
      ep: ep.ep,
      seconds: ep.seconds,
      targetSeconds: ep.targetSeconds,
      segments: ep.segments.map((seg) => {
        const imgs = framesFor(framesDir, seg.id, seg.cuts.length, htmlDir);
        return {
          id: seg.id,
        sceneIndex: seg.sceneIndex,
        sceneName: seg.sceneName,
        sceneId: seg.sceneId,
        blocking: seg.blocking,
        soundscape: seg.soundscape,
        music: seg.music,
        seconds: seg.seconds,
        startAt: seg.startAt,
        endAt: seg.endAt,
        firstFrame: seg.firstFrame,
        motion: seg.motion,
        full: seg.full,
        cuts: seg.cuts.map((c, i) => ({
          no: c.no,
          in: c.in,
          out: c.out,
          seconds: c.seconds,
          sizeZh: c.sizeZh,
          intensity: Math.min(1, (SIZE_INTENSITY[c.size] ?? 0.5) + (c.lines.length ? 0.15 : 0)),
          camera: c.camera,
          characters: c.characters.map((id) => res.flat.castById.get(id)?.name || id),
          shot: c.shot,
          frame: c.frame,
          acting: c.acting,
          emotion: c.emotion,
          lines: c.lines,
          img: imgs[i] || null,
        })),
        };
      }),
    })),
  };
}

const TEMPLATE = String.raw`<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 分镜看板</title>
<style>
:root{--bg:#0b0d12;--panel:#121620;--panel2:#0f131b;--line:#222a38;--fg:#e8edf6;--dim:#8b98ac;--accent:#ff6a3d;--ok:#37c98a;--bad:#ff5468}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
header{position:sticky;top:0;z-index:9;background:linear-gradient(180deg,#0b0d12 70%,rgba(11,13,18,.86));border-bottom:1px solid var(--line);padding:14px 20px}
h1{margin:0 0 6px;font-size:17px;letter-spacing:.02em}
.kpi{display:flex;gap:18px;flex-wrap:wrap;color:var(--dim);font-size:12px}
.kpi b{color:var(--fg);font-weight:600}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;border:1px solid}
.badge.ok{color:var(--ok);border-color:#1f5f47;background:#0e2419}
.badge.bad{color:var(--bad);border-color:#5f2028;background:#240e12}
main{display:grid;grid-template-columns:minmax(320px,420px) 1fr;min-height:calc(100vh - 96px)}
#list{border-right:1px solid var(--line);overflow:auto;max-height:calc(100vh - 96px);padding:12px}
.ep{color:var(--dim);font-size:12px;margin:14px 4px 6px;letter-spacing:.14em}
.seg{border:1px solid var(--line);border-radius:10px;margin-bottom:10px;overflow:hidden;background:var(--panel2)}
.seg>summary{cursor:pointer;padding:8px 10px;display:flex;justify-content:space-between;gap:8px;align-items:baseline;background:var(--panel);list-style:none}
.seg>summary::-webkit-details-marker{display:none}
.sid{font-weight:600;color:var(--accent);font-variant-numeric:tabular-nums}
.smeta{color:var(--dim);font-size:12px}
.shot{display:grid;grid-template-columns:18px 74px 1fr auto;gap:8px;padding:6px 10px;border-top:1px solid #171d28;cursor:pointer;align-items:center}
.shot:hover{background:#161c28}
.shot.sel{background:#1c2433;box-shadow:inset 3px 0 0 var(--accent)}
.tc{color:var(--dim);font:11px/1.4 ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.sz{font-size:11px;color:#b9c6da;border:1px solid var(--line);border-radius:4px;padding:0 5px;text-align:center}
.txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#cfd8e6}
.num{color:#5c6a80;font-size:11px;font-variant-numeric:tabular-nums}
#detail{padding:18px 22px;overflow:auto;max-height:calc(100vh - 96px)}
.card{border:1px solid var(--line);border-radius:12px;background:var(--panel);padding:14px 16px;margin-bottom:14px}
.card h3{margin:0 0 8px;font-size:13px;color:var(--dim);font-weight:600;letter-spacing:.08em}
.pre{white-space:pre-wrap;word-break:break-word;color:#dfe7f3;font-size:13px}
.row{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:6px}
button{background:#1d2636;color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:3px 10px;font-size:12px;cursor:pointer}
button:hover{border-color:var(--accent);color:var(--accent)}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:900px){main{grid-template-columns:1fr}#list{max-height:none;border-right:0;border-bottom:1px solid var(--line)}.pair{grid-template-columns:1fr}}
.curve{width:100%;height:64px;display:block}
.err{color:var(--bad)}.warnline{color:#e5b455}
.tag{display:inline-block;border:1px solid var(--line);border-radius:4px;padding:0 6px;margin:0 6px 6px 0;font-size:12px;color:#b9c6da}
.thumb{display:block;max-width:100%;max-height:280px;object-fit:contain;border-radius:8px;border:1px solid var(--line);margin:10px auto 0;cursor:zoom-in;background:#05070b}
.dim{color:var(--dim)}
.dlg{border-left:2px solid var(--accent);padding-left:8px;color:#f0d7c8;margin:6px 0}
</style></head><body>
<header>
  <h1 id="ttl"></h1>
  <div class="kpi" id="kpi"></div>
  <div class="kpi" id="issues" style="margin-top:6px"></div>
  <div class="kpi" id="run" style="margin-top:6px"></div>
</header>
<main>
  <section id="list"></section>
  <section id="detail"><div class="card"><h3>使用说明</h3><div class="pre">左侧点段展开逐镜，点镜看这一镜的时间码、首帧提示词与运动提示词；右侧按钮直接复制。
同一段里「首帧」只描述第 0 秒的静态画面，「运动」只描述这几秒怎么动——⑨ 有 keyframe 图时只发运动段。</div></div></section>
</main>
<script>const DATA=__DATA__;</script>
<script>
(function(){
  const D=DATA, $=(s)=>document.querySelector(s);
  document.title=D.title+' · 分镜看板'; $('#ttl').textContent=D.title;
  const s=D.stats;
  $('#kpi').innerHTML=['集 <b>'+s.episodes+'</b>','段 <b>'+s.segments+'</b>','镜 <b>'+s.cuts+'</b>',
    '总时长 <b>'+s.seconds+'s</b>',
    s.errors?'<span class="badge bad">硬校验 '+s.errors.length+' 项未过</span>':'<span class="badge ok">硬校验通过</span>',
    (D.warns.length||s.warns)?'<span class="badge bad" style="color:#e5b455;border-color:#5a4520;background:#241d0e">告警 '+(D.warns.length||s.warns)+'</span>':''
  ].join('<span style="width:1px;height:10px;background:#222a38"></span>');
  $('#issues').innerHTML=(D.errors.slice(0,4).map(e=>'<span class="err">✗ '+esc(e.detail)+'</span>').join('<br>')
    +(D.errors.length>4?'<br><span class="err">…另有 '+(D.errors.length-4)+' 项</span>':''))
    || (D.warns.length?'<span class="warnline">'+D.warns.length+' 条告警（不阻断）</span>':'');
  // 页头状态带：画风锁 / 变更集（board.json 同目录有这些文件时才出现）
  (function(){
    const R=D.run; if(!R) return;
    const bits=[];
    if(R.styleLock){
      const L=R.styleLock;
      bits.push(R.styleStale
        ? '<span class="badge bad">画风已变 · 旧资产待重出</span>'
        : '<span class="badge ok">画风已锁 '+esc(L.genre||'-')+' / '+esc(L.look||'-')+' / '+esc(L.aspect||'-')+'</span>');
    }
    if(R.styleStale){
      const f=R.styleStale.from||{}, t=R.styleStale.to||{};
      bits.push('<span class="warnline">题材/画风 '+(esc(f.genre||'-')+' → '+esc(t.genre||'-'))+'</span>');
    }
    if(R.changeSet){
      const c=R.changeSet;
      bits.push(c.first
        ? '<span class="badge ok">变更集基线（'+c.total+' 段，下次重切起只显示真实改动）</span>'
        : '<span class="badge '+(c.changed?'bad':'ok')+'">'
          +(c.changed?('变更集 新增 '+c.added+' / 改动 '+c.edited+' / 删除 '+c.removed):'变更集无变化')
          +'（共 '+c.total+' 段）</span>');
    }
    if(bits.length) $('#run').innerHTML=bits.join('<span style="width:1px;height:10px;background:#222a38"></span>');
  })();
  function esc(t){return String(t??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
  function curve(cuts){
    const w=300,h=64,n=cuts.length; if(!n) return '';
    const pts=cuts.map((c,i)=>[n===1?w/2:(i/(n-1))*(w-10)+5, h-6-(c.intensity*(h-14))]);
    const line=pts.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' ');
    const area=line+' L'+w+' '+(h-2)+' L0 '+(h-2)+' Z';
    return '<svg class="curve" viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none">'
      +'<path d="'+area+'" fill="rgba(255,106,61,.14)"/><path d="'+line+'" fill="none" stroke="#ff6a3d" stroke-width="1.6"/></svg>';
  }
  function fmt(t){const m=Math.floor(t/60),s=(t%60);return String(m).padStart(2,'0')+':'+s.toFixed(2).padStart(5,'0');}
  const list=$('#list');
  D.episodes.forEach(ep=>{
    const h=document.createElement('div');h.className='ep';
    h.textContent='E'+String(ep.ep).padStart(2,'0')+' · '+ep.seconds+'s'+(ep.targetSeconds?' / 目标 '+ep.targetSeconds+'s':'');
    list.appendChild(h);
    ep.segments.forEach(seg=>{
      const d=document.createElement('details');d.className='seg';
      d.innerHTML='<summary><span class="sid">'+seg.id+'</span><span class="smeta">'
        +'S'+String(seg.sceneIndex).padStart(2,'0')+' '+(seg.sceneName||'')+' · '+seg.cuts.length+' 镜 · '+seg.seconds+'s</span></summary>';
      seg.cuts.forEach((c,ci)=>{
        const row=document.createElement('div');row.className='shot';row.dataset.k=seg.id+'#'+c.no;
        row.innerHTML='<span class="num">'+c.no+'</span><span class="tc">'+fmt(c.in)+'<br>'+fmt(c.out)+'</span>'
          +'<span class="txt">'+esc(c.sizeZh)+' · '+esc(c.shot||c.frame).slice(0,80)+'</span>'
          +'<span class="num">'+c.seconds+'s</span>';
        row.onclick=()=>{document.querySelectorAll('.shot.sel').forEach(x=>x.classList.remove('sel'));row.classList.add('sel');show(seg,c);};
        d.appendChild(row);
      });
      list.appendChild(d);
    });
  });
  // 首次打开就选第一镜：右侧不留空白，用户一眼看到能复制什么。
  const firstSeg=document.querySelector('.seg'); if(firstSeg) firstSeg.open=true;
  const firstShot=document.querySelector('.shot'); if(firstShot) firstShot.click();
  function copy(t,btn){navigator.clipboard&&navigator.clipboard.writeText(t).then(()=>{btn.textContent='已复制';setTimeout(()=>btn.textContent='复制',1200);})
    .catch(()=>{const a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove();btn.textContent='已复制';setTimeout(()=>btn.textContent='复制',1200);});}
  function show(seg,c){
    const chars=c.characters.length?c.characters.map(x=>'<span class="tag">'+esc(x)+'</span>').join(''):'<span class="dim">空镜</span>';
    const dlgs=c.lines.map(l=>'<div class="dlg">'+esc(l.speaker?l.speaker+'：':'')+esc(l.text)+'</div>').join('');
    $('#detail').innerHTML=
      '<div class="card"><div class="row"><h3 style="margin:0">'+seg.id+' #'+c.no+' · '+fmt(c.in)+' – '+fmt(c.out)+'（'+c.seconds+'s）</h3></div>'
      +'<div>'+chars+(c.sizeZh?'<span class="tag">'+esc(c.sizeZh)+'</span>':'')+(c.camera?'<span class="tag">'+esc(c.camera)+'</span>':'')+'</div>'
      +(dlgs?'<div style="margin-top:8px">'+dlgs+'</div>':'')
      +(c.acting?'<div class="dlg" style="border-color:#4aa3ff;margin-top:10px"><b>表演</b>　'+esc(c.acting)+'</div>':'')
      +(c.emotion?'<div class="dlg" style="border-color:#4aa3ff"><b>情绪</b>　'+esc(c.emotion)+'</div>':'')
      +(c.shot?'<div class="pre" style="margin-top:8px">'+esc(c.shot)+'</div>':'')
      +(c.img?'<img class="thumb" src="'+c.img.src+'" data-full="'+c.img.full+'" onclick="window.open(this.dataset.full)">':'')
      +'</div>'
      +'<div class="pair">'
      +'<div class="card"><div class="row"><h3 style="margin:0">首帧提示词</h3><button id="b1">复制</button></div><div class="pre">'+esc(seg.firstFrame||'（该段未生成双段提示词，重新跑 ⑦ 分镜即可）')+'</div></div>'
      +'<div class="card"><div class="row"><h3 style="margin:0">运动提示词</h3><button id="b2">复制</button></div><div class="pre">'+esc(seg.motion||'（同上）')+'</div></div>'
      +'</div>'
      +'<div class="card"><div class="row"><h3 style="margin:0">整段提示词（⑨ 实际发送的基线）</h3><button id="b3">复制</button></div><div class="pre">'+esc(seg.full||'（空）')+'</div></div>'
      +'<div class="card"><div class="row"><h3 style="margin:0">本段走位与声音</h3><button id="b4">复制</button></div><div class="pre">'+esc(seg.blocking)+'\n\n环境音效：'+esc(seg.soundscape)+'\n背景音乐：'+esc(seg.music)+'</div>'+curve(seg.cuts)+'</div>';
    const b1=$('#b1'),b2=$('#b2'),b3=$('#b3'),b4=$('#b4');
    b1&&(b1.onclick=()=>copy(seg.firstFrame||'',b1));
    b2&&(b2.onclick=()=>copy(seg.motion||'',b2));
    b3&&(b3.onclick=()=>copy(seg.full||'',b3));
    b4&&(b4.onclick=()=>copy('【人物关系与构图逻辑】\n'+seg.blocking+'\n\n环境音效：'+seg.soundscape+'\n背景音乐：'+seg.music,b4));
    document.querySelector('#detail').scrollTop=0;
  }
})();
</script></body></html>`;

export function renderBoard(res, { framesDir = '', htmlDir = '.', title = '', source = '', boardPath = '' } = {}) {
  const run = boardPath ? readRunState(boardPath) : null;
  const data = buildData(res, { framesDir, htmlDir, title, source, run });
  const json = JSON.stringify(data).replace(/</g, '\\u003c').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');
  return TEMPLATE.replace(/__TITLE__/g, () => esc(title || source || '分镜看板')).replace('__DATA__', () => json);
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

function main() {
  const argv = parseArgs(process.argv.slice(2));
  const cmd = argv._[0] === 'check' || argv._[0] === 'render' ? argv._[0] : 'all';
  const rest = cmd === 'all' ? argv._ : argv._.slice(1);
  const boardPath = rest[0];
  if (!boardPath) {
    console.error('用法：node board.mjs check|render <storyboard.json> [out.html] [--script s] [--cast c] [--art a] [--cast-dir d] [--frames f]');
    process.exit(2);
  }
  const board = readJson(boardPath, '分镜 JSON');
  const script = argv.opts.script ? readJson(argv.opts.script, 'script.json') : null;
  const cast = argv.opts.cast ? readJson(argv.opts.cast, 'cast.json') : null;
  const art = argv.opts.art ? readJson(argv.opts.art, 'art.json') : null;
  const tolerance = script?.params?.tolerance;
  const res = checkBoard(board, { script, cast, art, castDir: argv.opts['cast-dir'], tolerance });

  if (cmd === 'check') {
    console.log(argv.opts.json ? JSON.stringify({ stats: res.stats, errors: res.errors, warns: res.warns }, null, 2) : formatReport(res));
    process.exit(res.errors.length ? 1 : 0);
  }

  const outHtml = rest[1] || path.join(path.dirname(boardPath), 'board.html');
  const htmlDir = path.dirname(path.resolve(outHtml));
  const html = renderBoard(res, {
    framesDir: argv.opts.frames || '',
    htmlDir,
    title: argv.opts.title || '',
    source: board?.source || '',
    boardPath,
  });
  fs.mkdirSync(htmlDir, { recursive: true });
  fs.writeFileSync(outHtml, html, 'utf8');
  console.log(formatReport(res));
  console.log(`看板：${outHtml}`);
  if (JSON.stringify(argv.opts).includes('"json"')) console.log(JSON.stringify(res.stats));
  process.exit(cmd === 'all' && res.errors.length ? 1 : 0);
}

if (import.meta.url === `file://${process.argv[1]}` || process.argv[1]?.endsWith('board.mjs')) {
  try {
    main();
  } catch (e) {
    console.error(e.usage ? e.message : (e.stack || e.message));
    process.exit(2);
  }
}
