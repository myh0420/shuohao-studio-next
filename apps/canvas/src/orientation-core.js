// orientation-core.js —— 统一方位检视器的纯逻辑层（零依赖、可单测）
//
// 三套视图的统一规则：
//   · staging.json 是唯一空间真相源：器物 plan 框 + 人物 item/side/along/facing
//   · board.json 的 cuts[] 只给相对偏移：cameraPosition / eyeline / lens / focus
//   · 本模块把两者映射到同一坐标系（0..1 平面，上北下南左西右东），
//     派生出「开场基准 + 本镜机位/视线」的可视化图元
//
// 绝不再从中文字符串猜绝对坐标：没有 staging 基准时返回 fallback=false，UI 明示。

export const DIR_ANGLE = {
  north: -90, northeast: -45, east: 0, southeast: 45,
  south: 90, southwest: 135, west: 180, northwest: -135,
};

export function cameraOffset(seg) {
  const cuts = Array.isArray(seg && seg.cuts) ? seg.cuts : [];
  const cut = cuts.find((c) => c && Array.isArray(c.beats) && c.beats[0] === 1) || cuts[0] || {};
  const cp = String(cut.cameraPosition || '');
  let offset = null;
  let kind = 'unknown';
  // 高机位不是平面方位：明确标注，不硬塞进东南西北
  if (/俯拍|俯视|俯\d|鸟瞰|顶拍/.test(cp)) kind = 'high';
  else if (/背面|背后|反打|侧后方/.test(cp)) { offset = 180; kind = 'back'; }
  else if (/侧面|侧跟|侧拍/.test(cp)) { offset = /左/.test(cp) ? -90 : 90; kind = 'side'; }
  else if (/正面|平视/.test(cp)) { offset = 0; kind = 'front'; }
  const m = String(cut.lens || '').match(/(\d+)/);
  const lens = m ? Number(m[1]) : 35;
  const fov = lens <= 24 ? 74 : lens <= 35 ? 56 : lens <= 50 ? 42 : lens <= 85 ? 28 : 18;
  return {
    offset, fov, lens, kind,
    cameraPosition: cp,
    eyeline: String(cut.eyeline || ''),
    focus: String(cut.focus || ''),
    shot: String(cut.shot || ''),
  };
}

// placePoint 的确定性实现（与 novel-staging.mjs stagingCore 内同算法）
export function placePoint(item, side, along = 0.5) {
  const [x0, y0, x1, y1] = item.plan || [0, 0, 1, 1];
  const t = Math.max(0, Math.min(1, Number(along) || 0));
  const GAP = 0.035;
  if (side === 'north') return { x: x0 + (x1 - x0) * t, y: y0 - GAP };
  if (side === 'south') return { x: x0 + (x1 - x0) * t, y: y1 + GAP };
  if (side === 'west') return { x: x0 - GAP, y: y0 + (y1 - y0) * t };
  if (side === 'east') return { x: x1 + GAP, y: y0 + (y1 - y0) * t };
  return { x: (x0 + x1) / 2, y: (y0 + y1) / 2 };
}

export function sceneByIndex(staging, ep, sceneIndex) {
  if (!staging || !Array.isArray(staging.scenes)) return null;
  return staging.scenes.find((s) => Number(s.ep) === Number(ep) && Number(s.scene) === Number(sceneIndex)) || null;
}

export function locationOf(staging, scene) {
  if (!staging || !scene || !scene.sceneId) return null;
  return (staging.locations || []).find((l) => l.sceneId === scene.sceneId) || null;
}

// 把一条 segment 映射到基准场景的派生视图；无 staging 时 fallback=false
export function deriveSceneView(staging, board, segment) {
  if (!staging || !segment) return { fallback: true, reason: '缺少 staging.json 基准' };
  const ep = Number((board.episodes || []).find((e) => (e.segments || []).some((s) => s.id === segment.id))?.ep ?? 1);
  const scene = sceneByIndex(staging, ep, segment.sceneIndex);
  if (!scene) return { fallback: true, reason: `staging 里没有 ep${ep} 第 ${segment.sceneIndex} 场` };
  const loc = locationOf(staging, scene);
  if (!loc) return { fallback: true, reason: '场景没有对应的地点/器物坐标' };

  const items = (loc.items || []).filter((i) => Array.isArray(i.plan) && i.plan.length === 4);
  const byName = new Map(items.map((i) => [i.name, i]));
  const people = [];
  for (const p of scene.places || []) {
    if (!p.present || !p.item) continue;
    const item = byName.get(p.item);
    if (!item) continue;
    const pt = placePoint(item, p.side, p.along);
    people.push({
      name: p.name, x: pt.x, y: pt.y,
      facing: DIR_ANGLE[p.facing] ?? 90,
      posture: p.posture || 'stand',
      item: p.item,
    });
  }
  const cam = cameraOffset(segment);
  const focusPeople = people.filter((p) => cam.focus && (cam.focus.includes(p.name) || p.name.includes(cam.focus)));
  // 视线：优先 eyeline 里点名的人，否则整个场景中心
  const eyeTargets = [];
  if (cam.eyeline) {
    for (const p of people) if (cam.eyeline.includes(p.name)) eyeTargets.push(p);
  }
  return {
    fallback: false,
    sceneId: scene.sceneId,
    locationName: loc.name,
    sceneLabel: `E${ep} S${segment.sceneIndex}`,
    items: items.map((i) => ({ name: i.name, plan: i.plan, round: !!i.round, on: !!i.on })),
    people,
    camera: {
      offsetDeg: cam.offset,
      kind: cam.kind,
      fov: cam.fov,
      position: cam.cameraPosition,
      shot: cam.shot,
      eyeline: cam.eyeline,
      focus: cam.focus,
    },
    focusNames: focusPeople.map((p) => p.name),
    eyeTargetNames: eyeTargets.map((p) => p.name),
    blocking: String(segment.blocking || ''),
    segmentId: segment.id,
  };
}

export function segmentsForScene(board, ep, sceneIndex) {
  const out = [];
  for (const e of board.episodes || []) {
    if (Number(e.ep) !== Number(ep)) continue;
    for (const s of e.segments || []) if (Number(s.sceneIndex) === Number(sceneIndex)) out.push(s);
  }
  return out;
}

export function sceneList(board, staging) {
  const out = [];
  for (const e of board.episodes || []) {
    const seen = new Set();
    for (const s of e.segments || []) {
      const k = Number(s.sceneIndex);
      if (!k || seen.has(k)) continue;
      seen.add(k);
      const sc = sceneByIndex(staging, e.ep, k);
      const loc = locationOf(staging, sc);
      out.push({
        ep: Number(e.ep), scene: k,
        label: `E${e.ep} S${k} · ${loc ? loc.name : (sc ? sc.sceneId : `场景 ${k}`)}`,
        hasBase: !!(sc && loc),
      });
    }
  }
  return out;
}
