// three-intro：片头三秒。WebGL 画一层 3D 开场，再贴回 2D 画布。
//
// 为什么能贴回来：内核（core.js）只认一个 2D 画布，所有图板都是画它。这里另起一块
// 离屏 WebGL 画布，每帧 render 完 drawImage 上去——对内核来说它仍然只是一张图，
// 对观众来说它是真的三维（环在转、网格在走、标题从远处推近）。
//
// 三条纪律：
//   1. 时间仍然是入参。所有动画都由 t 算，不用 clock、不累加 delta —— 同一 t 必然同一张图。
//   2. 失败必须回落。WebGL 起不来（没显卡、被禁、上下文丢失）就画 2D 兜底版，
//      绝不留一块黑屏给整条片子。
//   3. 尺寸自适应。竖屏相机退远、标题字号放大，横屏反之。
const THREE_INTRO_READY = (function () {
  if (typeof THREE === "undefined") return false;
  try {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl"));
  } catch (e) { return false; }
})();

const TI = {
  renderer: null, scene: null, cam: null, ring: null, core: null,
  grid: null, title: null, dust: null, ok: false, w: 0, h: 0,
};

function tiTexture(title, sub) {
  const c = document.createElement("canvas");
  const cw = 1024, ch = 320;
  c.width = cw; c.height = ch;
  const g = c.getContext("2d");
  g.clearRect(0, 0, cw, ch);
  g.textAlign = "center";
  g.textBaseline = "middle";
  g.fillStyle = "#ffffff";
  g.font = "700 92px " + FS;
  g.fillText(title, cw / 2, ch * 0.40);
  // 副标题 + 那条下划线：与图板版的「大字块」同一套语言
  g.fillStyle = C.accent;
  g.fillRect(cw * 0.34, ch * 0.60, cw * 0.32, 6);
  if (sub) {
    g.fillStyle = rgba(C.fg, 0.72);
    g.font = "400 34px " + FS;
    g.fillText(sub, cw / 2, ch * 0.76);
  }
  const t = new THREE.CanvasTexture(c);
  t.anisotropy = 4;
  return t;
}

function tiEnsure() {
  if (TI.ok) return true;
  if (!THREE_INTRO_READY) return false;
  try {
    const r = new THREE.WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
    r.setPixelRatio(1);
    r.setSize(W, H, false);
    r.setClearColor(0x05070c, 1);
    const sc = new THREE.Scene();
    sc.fog = new THREE.Fog(0x05070c, 5.4, 13.0);
    const cam = new THREE.PerspectiveCamera(52, W / H, 0.1, 60);
    // 相机距离按画幅定：竖屏宽度只有 1080，用横屏那套距离会把环顶到画框边。
    cam.position.set(0, D.portrait ? 1.05 : 0.55, D.portrait ? 7.8 : 5.6);

    // 环：主体。tube 细一点才有"金属丝"的感觉，粗了像甜甜圈。
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(1.55, 0.045, 12, 128),
      new THREE.MeshBasicMaterial({ color: new THREE.Color(C.accent) })
    );
    ring.rotation.set(-0.62, 0, 0);
    sc.add(ring);

    // 第二道更细的环，反向转，制造纵深
    const ring2 = new THREE.Mesh(
      new THREE.TorusGeometry(1.15, 0.018, 8, 96),
      new THREE.MeshBasicMaterial({ color: new THREE.Color(C.fg) })
    );
    ring2.material.opacity = 0.34;
    ring2.material.transparent = true;
    ring2.rotation.set(0.9, 0.35, 0);
    sc.add(ring2);

    // 核心：一张径向渐变贴图当发光球，比加光源便宜也更可控
    const cc = document.createElement("canvas");
    cc.width = cc.height = 256;
    const cg = cc.getContext("2d");
    const rg = cg.createRadialGradient(128, 128, 0, 128, 128, 128);
    rg.addColorStop(0, rgba(C.accent, 0.95));
    rg.addColorStop(0.28, rgba(C.accent, 0.42));
    rg.addColorStop(1, rgba(C.accent, 0));
    cg.fillStyle = rg;
    cg.fillRect(0, 0, 256, 256);
    const coreTex = new THREE.CanvasTexture(cc);
    const core = new THREE.Sprite(new THREE.SpriteMaterial({
      map: coreTex, transparent: true, depthWrite: false,
      blending: THREE.AdditiveBlending,
    }));
    core.scale.set(3.4, 3.4, 1);
    sc.add(core);

    // 地面网格：往前跑，速度由 t 决定
    const grid = new THREE.GridHelper(26, 26, new THREE.Color(C.accent), new THREE.Color(C.rule));
    grid.position.set(0, -1.35, -3);
    grid.material.opacity = 0.45;
    grid.material.transparent = true;
    sc.add(grid);

    // 浮尘：几十个点，位置按 t 做纵向循环
    const n = 90, pos = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      pos[i * 3] = (Math.random() * 2 - 1) * 4.6;
      pos[i * 3 + 1] = (Math.random() * 2 - 1) * 2.6;
      pos[i * 3 + 2] = (Math.random() * 2 - 1) * 5 - 1;
    }
    const dg = new THREE.BufferGeometry();
    dg.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    const dust = new THREE.Points(dg, new THREE.PointsMaterial({
      color: new THREE.Color(C.fg), size: 0.035, transparent: true, opacity: 0.5,
      depthWrite: false,
    }));
    sc.add(dust);

    TI.renderer = r; TI.scene = sc; TI.cam = cam; TI.ring = ring;
    TI.ring2 = ring2; TI.core = core; TI.grid = grid; TI.dust = dust;
    TI.w = W; TI.h = H;
    TI.ok = true;
    return true;
  } catch (e) {
    TI.ok = false;
    return false;
  }
}

// 片头镜头：环转、网格走、标题从远处推到眼前，最后 0.4 秒整体压暗交给下一镜。
function tiDraw(S, p, t) {
  const r = TI.renderer;
  const push = easeInOut(clamp(p / 0.85, 0, 1));
  const z0 = D.portrait ? 7.8 : 5.6;
  const camZ = z0 - push * 1.1;
  TI.cam.position.z = camZ;
  TI.cam.lookAt(0, 0.05, 0);
  TI.ring.rotation.z = p * Math.PI * 1.15;
  TI.ring.rotation.y = 0.25 + Math.sin(p * Math.PI * 2) * 0.18;
  TI.ring2.rotation.x = 0.9 + p * Math.PI * 0.8;
  TI.ring2.rotation.z = -p * Math.PI * 0.6;
  // 核心随"读数"呼吸：不是自走动画，p 定了它就定了
  const pulse = 0.86 + Math.sin(p * Math.PI * 6.0) * 0.14;
  TI.core.scale.set(3.4 * pulse, 3.4 * pulse, 1);
  TI.core.material.opacity = 0.55 + 0.45 * (1 - push);
  // 网格往前跑：一位小数取模，避免浮点累积
  TI.grid.position.z = -3 + ((p * 9.0) % 1.0) * 1.0;
  TI.dust.rotation.y = p * 0.5;
  TI.dust.position.y = ((p * 1.6) % 0.8) - 0.4;

  // 标题纹理按文字缓存：同一页里若有两个片头镜、文字不同，不能沿用上一张
  const tkey = (S.text || "") + "|" + (S.sub || "") + "|" + (D.title || "");
  if (TI.title && TI.titleKey !== tkey) {
    TI.scene.remove(TI.title);
    TI.title.material.map.dispose();
    TI.title.material.dispose();
    TI.title = null;
  }
  if (!TI.title) {
    TI.titleKey = tkey;
    const tex = tiTexture(S.text || D.title || (S.label || ""), S.sub || "");
    const mat = new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false });
    const aspect = 1024 / 320;
    const tw = D.portrait ? 3.5 : 4.4;
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(tw, tw / aspect), mat);
    mesh.position.set(0, D.portrait ? 0.15 : 0.02, 0.2);
    TI.scene.add(mesh);
    TI.title = mesh;
  }
  // 标题三层节奏：淡入（0–0.3）、停住、结尾随整体压暗
  const tin = clamp(p / 0.30, 0, 1);
  const tout = 1 - clamp((p - 0.86) / 0.14, 0, 1);
  TI.title.material.opacity = easeOut(tin) * (0.35 + 0.65 * tout);
  TI.title.position.z = 0.2 + (1 - easeOut(tin)) * -3.4;
  // 结尾那一下压暗：直接画一层半透明黑，比改 renderer 清屏色便宜
  TI.renderer.render(TI.scene, TI.cam);
  ctx.drawImage(TI.renderer.domElement, 0, 0, W, H);
  const dim = clamp((p - 0.86) / 0.14, 0, 1);
  if (dim > 0.001) {
    ctx.save();
    ctx.fillStyle = "rgba(0,0,0," + (dim * 0.85).toFixed(3) + ")";
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
  }
}

// 2D 兜底：没有 WebGL 时也不许黑屏。三道弧 + 推近的标题，与 3D 版同一个语言。
function tiFallback(S, p, t) {
  ctx.save();
  const cx = W / 2, cy = H * (D.portrait ? 0.40 : 0.42);
  const R = Math.min(W, H) * (D.portrait ? 0.16 : 0.22);
  for (let k = 0; k < 3; k++) {
    const a0 = p * Math.PI * 1.6 + k * 2.1;
    ctx.beginPath();
    ctx.arc(cx, cy, R + k * R * 0.22, a0, a0 + 1.5);
    ctx.strokeStyle = k === 0 ? C.accent : rgba(C.fg, 0.28 - k * 0.06);
    ctx.lineWidth = Math.max(2, W * 0.0022);
    ctx.stroke();
  }
  const f = fitText(S.text || D.title || "", W - 2 * PAD, H * 0.3,
                    W * (D.portrait ? 0.10 : 0.055), 34, false, 1.3);
  const rise = (1 - easeOut(clamp(p / 0.4, 0, 1))) * 40;
  linesOut(f.lines, f.size, PAD, cy + R * 1.6 + rise, C.fg, 1.3);
  ctx.restore();
}

SCENE.register("three-intro", function (S, p, t) {
  if (tiEnsure()) tiDraw(S, p, t);
  else tiFallback(S, p, t);
});
