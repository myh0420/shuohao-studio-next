// character-qc · 后端调用层（IO）
//
// 「双做」架构：视觉 API 主力 + OmniStudio 本地视觉兜底。
// 二者都是 OpenAI 兼容的 vision chat completions，仅 baseUrl / key / model 来源不同。
//   - api    ：云端视觉 API（如 OpenAI gpt-4o / agnes vision / 任意兼容端点）
//   - local  ：OmniStudio 本地网关（本机优先、免费、离线可用，作为兜底）
// auto 模式：先打 api，失败（网络/key/解析）自动回 local。
//
// 无网络 / 无 key 时不会崩——dryRun 只构造请求不发送；真实调用失败会回退并标注。

import { readFileSync, existsSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { systemPrompt, userPrompt, parseVerdict, loadBibleCards, selectBackends,
         l3SystemPrompt, l3UserPrompt, parseLayerVerdict } from './core.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));

/* 配置：config.local.json（不进版本库）+ 环境变量覆盖 */
export function loadConfig() {
  const cfg = { backends: { api: {}, local: {} } };
  try {
    const p = join(HERE, '..', 'config.local.json');
    if (existsSync(p)) Object.assign(cfg, JSON.parse(readFileSync(p, 'utf8')));
  } catch { /* 没配置就用默认 */ }
  // 环境变量覆盖（key 走 env，绝不落盘）。AGNES_API_KEY 作最后回退：
  // agnes 端点 OpenAI 兼容，流水线把图片 key 注入的也是这个名字。
  cfg.backends.api.baseUrl ||= process.env.CQ_API_BASE || 'https://api.openai.com/v1';
  cfg.backends.api.model ||= process.env.CQ_API_MODEL || 'gpt-4o';
  cfg.backends.api.key ||= process.env.CQ_API_KEY || process.env.OPENAI_API_KEY || process.env.AGNES_API_KEY || '';
  cfg.backends.local.baseUrl ||= process.env.CQ_LOCAL_BASE || 'http://localhost:8797/v1';
  cfg.backends.local.model ||= process.env.CQ_LOCAL_MODEL || 'omnistudio-vision';
  cfg.backends.local.key ||= process.env.CQ_LOCAL_KEY || '';
  // 流水线注入的视觉后端链（配置页「故障转移 → 漂移检测」的优先级顺序）。
  // 未设置时完全保持旧行为：只有 api + local 两个后端（auto → api 失败回 local）。
  // chainN 作为键而非直接用 profile 名，避免与 api/local 冲突；label 用于报告展示。
  cfg.backends = cfg.backends || { api: {}, local: {} };
  try {
    const raw = process.env.CQ_BACKENDS;
    if (raw) {
      const chain = JSON.parse(raw);
      if (Array.isArray(chain) && chain.length) {
        const names = [];
        chain.forEach((b, i) => {
          if (!b || !b.baseUrl || !b.model) return;
          const key = `chain${i}`;
          cfg.backends[key] = {
            baseUrl: b.baseUrl,
            model: b.model,
            key: b.key || '',
            label: b.label || key,
          };
          names.push(key);
        });
        if (names.length) cfg.backendChain = names;
      }
    }
  } catch { /* 坏 JSON 就忽略，退回 api/local 旧行为 */ }
  return cfg;
}

function imageToDataUrl(path) {
  const buf = readFileSync(path);
  const ext = path.toLowerCase().endsWith('.png') ? 'png' : 'jpeg';
  return `data:image/${ext};base64,${buf.toString('base64')}`;
}

const ROLE_LABEL = {
  bible: '【身份圣经卡（基准）】', frame: '【待检帧】',
  frameA: '【上一镜（相邻帧对 A）】', frameB: '【当前镜（相邻帧对 B）】',
};

function buildMessages(system, user, images) {
  // images: [{ path, role: 'bible'|'frame'|'frameA'|'frameB' }]
  const content = [{ type: 'text', text: user }];
  for (const im of images) {
    content.push({ type: 'text', text: ROLE_LABEL[im.role] || '【图片】' });
    content.push({ type: 'image_url', image_url: { url: imageToDataUrl(im.path) } });
  }
  return [
    { role: 'system', content: system },
    { role: 'user', content },
  ];
}

const HTTP_TIMEOUT_MS = (parseInt(process.env.CQ_HTTP_TIMEOUT || '120', 10)) * 1000; // 单次请求超时
const HTTP_RETRIES = parseInt(process.env.CQ_HTTP_RETRIES || '2', 10); // 每后端额外重试次数

async function chatVisionOnce(endpoint, model, key, messages, timeoutMs) {
  const url = endpoint.replace(/\/$/, '') + '/chat/completions';
  const headers = { 'content-type': 'application/json' };
  if (key) headers.authorization = `Bearer ${key}`;
  const body = {
    model,
    messages,
    temperature: 0,
    response_format: { type: 'json_object' },
  };
  const res = await fetch(url, { method: 'POST', headers, body: JSON.stringify(body), signal: AbortSignal.timeout(timeoutMs) });
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${(await res.text().catch(() => '')).slice(0, 200)}`);
  const json = await res.json();
  const msg = json?.choices?.[0]?.message || {};
  // 推理型上游（agnes-2.5-flash / qwen3.8-27b 等）在短 max_tokens 或 JSON 模式下
  // 可能把答案全写进 reasoning_content、content 为空。与 webapp/text_utils.py
  // 的 _extract_llm_content() 兜底同理，这里也兜一层，避免 ⑩ 把「响应里没有 content」
  // 当成后端不可用而整批跳过漂移检测。
  const text = (typeof msg.content === 'string' && msg.content.trim())
    ? msg.content
    : (typeof msg.reasoning_content === 'string' && msg.reasoning_content.trim()
        ? msg.reasoning_content : '');
  if (!text) throw new Error('响应里没有 content / reasoning_content');
  return text;
}

async function chatVision(endpoint, model, key, messages) {
  // 带重试：agnes 等服务偶发 SSL handshake timed out / 网抖，直接放弃会污染整批扫描结果。
  let lastErr;
  for (let i = 0; i <= HTTP_RETRIES; i++) {
    try { return await chatVisionOnce(endpoint, model, key, messages, HTTP_TIMEOUT_MS); }
    catch (e) { lastErr = e; if (i < HTTP_RETRIES) await new Promise((r) => setTimeout(r, 3000 * (i + 1))); }
  }
  throw lastErr;
}

// opts: { mode, frame: absolutePath, bible: absolutePath, charName, dryRun, accessories?, faceHints? }
// accessories = 配饰线索（asset.json 动态提取）；faceHints = 锚点串三处面部特征（P0 → L2）
// 返回 { charName, frame, backend, raw, parsed, error }
export async function runQC(opts) {
  const { mode = 'auto', frame, bible, charName, dryRun = false, accessories = [], faceHints = [] } = opts;
  const cfg = loadConfig();
  // 显式 --backend api/local 始终优先（CLI 单测 / 强制本地视觉）；
  // 否则若流水线注入了链就按链顺序，没注入才走旧的 auto（api → local）。
  const backendOrder = (mode === 'api' || mode === 'local')
    ? [mode]
    : ((Array.isArray(cfg.backendChain) && cfg.backendChain.length)
      ? cfg.backendChain : selectBackends(mode, cfg.backends));

  for (const backend of backendOrder) {
    const bc = cfg.backends[backend] || {};
    const messages = buildMessages(systemPrompt(), userPrompt(charName, { accessories, faceHints }), [
      { path: bible, role: 'bible' },
      { path: frame, role: 'frame' },
    ]);
    if (dryRun) {
      return { charName, frame, backend: bc.label || backend, dryRun: true, request: { baseUrl: bc.baseUrl, model: bc.model, messages }, parsed: null, error: null };
    }
    try {
      const raw = await chatVision(bc.baseUrl, bc.model, bc.key, messages);
      const parsed = parseVerdict(raw);
      return { charName, frame, backend: bc.label || backend, raw, parsed, error: null };
    } catch (e) {
      // 该后端失败，尝试下一个（auto 下回退 local）
      if (backend === backendOrder[backendOrder.length - 1]) {
        return { charName, frame, backend: bc.label || backend, raw: null, parsed: null, error: `所有后端不可用：${e.message}` };
      }
      // 继续下一个后端
    }
  }
  return { charName, frame, backend: null, raw: null, parsed: null, error: '没有可用后端' };
}

/** 【P1 / L3】相邻帧成对检查：一次请求喂两张图，只判连续性六项。
 *  opts: { mode, frameA, frameB, pair, dryRun }
 *  返回 { backend, raw, parsed:{ok,items,summary}, error } —— 不碰旧的 runQC 逻辑。
 */
export async function runPairQC(opts) {
  const { mode = 'auto', frameA, frameB, pair = {}, dryRun = false } = opts;
  const cfg = loadConfig();
  const backendOrder = (mode === 'api' || mode === 'local')
    ? [mode]
    : ((Array.isArray(cfg.backendChain) && cfg.backendChain.length)
      ? cfg.backendChain : selectBackends(mode, cfg.backends));
  for (const backend of backendOrder) {
    const bc = cfg.backends[backend] || {};
    const messages = buildMessages(l3SystemPrompt(), l3UserPrompt(pair), [
      { path: frameA, role: 'frameA' },
      { path: frameB, role: 'frameB' },
    ]);
    if (dryRun) {
      return { backend: bc.label || backend, dryRun: true,
               request: { baseUrl: bc.baseUrl, model: bc.model, messages }, parsed: null, error: null };
    }
    try {
      const raw = await chatVision(bc.baseUrl, bc.model, bc.key, messages);
      const parsed = parseLayerVerdict(raw, 'L3');
      return { backend: bc.label || backend, raw, parsed, error: parsed.error };
    } catch (e) {
      if (backend === backendOrder[backendOrder.length - 1]) {
        return { backend: bc.label || backend, raw: null, parsed: null, error: `所有后端不可用：${e.message}` };
      }
    }
  }
  return { backend: null, raw: null, parsed: null, error: '没有可用后端' };
}

export { loadBibleCards };
