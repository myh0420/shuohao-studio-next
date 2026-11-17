#!/usr/bin/env node
/**
 * 修复固定题材模板问题：根据 art.json 的 style/source 字段，
 * 为 props 和 scenes 填充语义正确的兜底 prompt。
 *
 * 用法:
 *   node fix-prop-prompt.js <art.json> [--dry-run]
 */

import { readFileSync, writeFileSync } from 'fs';
import { resolve } from 'path';

const args = process.argv.slice(2);
let dryRun = false;
const filePath = args.find(a => a.endsWith('.json')) || args[0];
if (args.includes('--dry-run') || args.includes('-d')) dryRun = true;

if (!filePath) {
  console.error('用法: node fix-prop-prompt.js <art.json> [--dry-run]');
  process.exit(1);
}

// ------------------------------------------------------------------
// 风格探测：从 source/style/genre 推断应该用哪套模板
// ------------------------------------------------------------------
function inferStyle(doc) {
  const src = (doc.source || '').toLowerCase();
  const style = (doc.style || '').toLowerCase();
  const genre = (doc.genre || '').toLowerCase();

  // xianxia / 仙侠 / 古装 / 玄幻 等
  if (/xianxia|仙侠|古风|古装|玄幻|武侠/i.test(style + ' ' + genre + ' ' + src)) {
    return 'xianxia';
  }
  // modern / 都市 / 现实 / 悬疑 / 刑侦 等
  if (/modern|都市|现实|悬疑|刑侦|科幻|近未来/i.test(style + ' ' + genre + ' ' + src)) {
    return 'modern';
  }
  // 默认现代写实（更安全）
  return 'modern';
}

// ------------------------------------------------------------------
// 风格化 prompt 模板
// ------------------------------------------------------------------
const TEMPLATES = {
  xianxia: {
    prop: 'Chinese xianxia prop, {phrase}, pure white background, no people, no hands',
    env: 'Chinese period drama environment design, consistent materials, empty scene, cinematic lighting',
  },
  modern: {
    prop: 'modern realistic prop photography, {phrase}, pure white background, no people, no hands',
    env: 'realistic modern environment concept art, consistent materials, empty scene, cinematic lighting',
  },
};

// ------------------------------------------------------------------
// 核心修复逻辑
// ------------------------------------------------------------------
function fixDoc(doc) {
  const style = inferStyle(doc);
  const tpl = TEMPLATES[style] || TEMPLATES.modern;
  const changes = [];

  // --- 场景 ---
  for (const s of doc.scenes ?? []) {
    const img = s.image;
    if (!img || !img.prompt?.trim()) {
      img.prompt = tpl.env;
      changes.push(`[${s.id}] image.prompt → ${tpl.env}`);
    }
  }

  // --- 道具 ---
  for (const p of doc.props ?? []) {
    const img = p.image;
    if (!img || !img.prompt?.trim()) {
      const phrase = findPhrase(p.scale);
      img.prompt = tpl.prop.replace('{phrase}', phrase);
      changes.push(`[${p.id}] image.prompt → ${img.prompt}`);
    }
  }

  return changes;
}

// ------------------------------------------------------------------
// 辅助：提取尺度短语
// ------------------------------------------------------------------
const PROP_SCALES = {
  '手持级': 'handheld scale',
  '桌面级': 'tabletop scale',
  '家具级': 'furniture scale',
};

function findPhrase(scale) {
  return PROP_SCALES[scale] || 'tabletop scale';
}

// ------------------------------------------------------------------
// 主流程
// ------------------------------------------------------------------
try {
  const raw = readFileSync(resolve(filePath), 'utf-8');
  const doc = JSON.parse(raw);

  console.log(`源文件: ${filePath}`);
  console.log(`素材来源: ${doc.source || '(未知)'}`);
  console.log(`当前风格: ${doc.style || '(未指定)'}`);
  console.log(`推断风格: ${inferStyle(doc)}`);
  console.log();

  const changes = fixDoc(doc);

  if (changes.length === 0) {
    console.log('✓ 无需修改（所有 prompt 均已填充）');
    process.exit(0);
  }

  console.log(`发现 ${changes.length} 处待修复:`);
  for (const c of changes) console.log(`  - ${c}`);
  console.log();

  if (dryRun) {
    console.log('[dry-run] 跳过写入');
  } else {
    const out = resolve(filePath);
    writeFileSync(out, JSON.stringify(doc, null, 2), 'utf-8');
    console.log(`✓ 已写入: ${out}`);
  }

} catch (e) {
  console.error('错误:', e.message);
  process.exit(2);
}
