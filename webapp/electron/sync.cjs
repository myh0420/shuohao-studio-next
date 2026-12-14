// 打包态专用：把安装包里的只读项目模板同步到用户可写数据目录。
// 设计要点：
//   1) 用户数据（output / .jobs / 配置 / 凭据 / 用户改过的 SKILL.md）目标已存在时永不覆盖；
//   2) 版本标记避免每次启动都全盘比对；
//   3) 首次安装或升级时，模板里的默认文件会复制过去，之后用户修改得以保留。
const fs = require('fs');
const path = require('path');

// 这些相对路径一旦在目标目录存在就不再覆盖（首次安装仍会从模板复制默认值）。
const PROTECTED_REL = [
  'output',
  'webapp/.jobs',
  'webapp/config.json',
  'webapp/credentials.json',
  'webapp/master_key.json',
  'webapp/electron/local-config.json',
  'webapp/logs',
  'config/models.json',
  'config/cast-intakes',
];

function isProtected(rel) {
  const norm = rel.split(path.sep).join('/');
  if (PROTECTED_REL.includes(norm)) return true;
  // 用户通过 Web 控制台在线编辑过的提示词与本机配置
  if (/^skills\/[^/]+\/SKILL\.md$/i.test(norm)) return true;
  if (/^skills\/[^/]+\/config\.local\.json$/i.test(norm)) return true;
  return false;
}

function copyFileIfChanged(src, dst) {
  try {
    const a = fs.statSync(src);
    let b = null;
    try { b = fs.statSync(dst); } catch { /* 目标不存在 */ }
    if (b && b.size === a.size && Math.abs(b.mtimeMs - a.mtimeMs) < 1000) return false;
    fs.copyFileSync(src, dst);
    return true;
  } catch {
    return false;
  }
}

function walk(srcDir, dstDir, baseRel, stats) {
  let entries;
  try { entries = fs.readdirSync(srcDir, { withFileTypes: true }); } catch { return; }
  for (const ent of entries) {
    const src = path.join(srcDir, ent.name);
    const rel = baseRel ? path.join(baseRel, ent.name) : ent.name;
    const dst = path.join(dstDir, ent.name);
    if (isProtected(rel) && fs.existsSync(dst)) {
      stats.skipped++;
      continue;
    }
    if (ent.isDirectory()) {
      try { fs.mkdirSync(dst, { recursive: true }); } catch { /* ignore */ }
      walk(src, dst, rel, stats);
    } else if (ent.isFile()) {
      if (copyFileIfChanged(src, dst)) stats.copied++;
      else stats.unchanged++;
    }
  }
}

// 返回 { copied, unchanged, skipped, fresh }
function syncProject({ templateDir, targetDir, versionFile, version }) {
  const stats = { copied: 0, unchanged: 0, skipped: 0, fresh: false };
  let current = '';
  try { current = fs.readFileSync(versionFile, 'utf8').trim(); } catch { /* 首次安装 */ }
  const exists = fs.existsSync(path.join(targetDir, 'webapp', 'server.py'));
  if (exists && current === version) return stats;

  stats.fresh = !exists;
  fs.mkdirSync(targetDir, { recursive: true });
  walk(templateDir, targetDir, '', stats);

  // 确保运行期必须可写的目录存在（模板里这些目录通常为空或不存在）
  for (const d of ['output', 'webapp/.jobs', 'config/cast-intakes', 'webapp/logs']) {
    try { fs.mkdirSync(path.join(targetDir, d), { recursive: true }); } catch { /* ignore */ }
  }
  try { fs.writeFileSync(versionFile, String(version)); } catch { /* ignore */ }
  return stats;
}

module.exports = { syncProject };
