// novel-storyboard · 模糊量词数据文件（文章 A10 硬门禁）
//
// 「加一个词就多一条拦截」：只在下面数组里加词，门禁与确定性修复端同时生效。
// 只拦**指向人**的模糊量词（很多人 / 一群弟子）；「许多卷宗」这类物件数量
// 不是点名制的管辖范围，交给美术/分镜图自己描述，避免把道具改成「卷宗×3」。
//
// 这组数据同时被 roll-call.mjs（门 + 修复）与 CLI 使用，别在别处复制正则。

export const VAGUE_QUANTIFIERS = [
  '一群', '一群群', '许多', '好多', '若干', '数名', '数位', '几位', '多位',
  '多名', '一批', '成群', '一堆', '好些', '大量', '无数', '数不清', '一众',
  '一群人', '若干人', '好多人', '很多人', '一群群的',
];

// 本身就已经是「一群人」的词，不需要后面再跟名词
export const VAGUE_BARE_PEOPLE = ['众人', '人群', '人们', '大家', '大伙', '群众'];

// 人物名词白名单（长词在前，避免「人群」被「人」吃掉）
export const PEOPLE_NOUNS = [
  '黑衣人', '人影', '人群', '弟子', '门人', '死士', '士兵', '侍卫', '护卫',
  '随从', '挑夫', '百姓', '路人', '观众', '群演', '族人', '帮众', '长老',
  '少年', '女子', '男子', '老者', '守卫', '乘客', '学生', '村民', '弟子',
  '人',
];

const _alt = (xs) => xs.slice().sort((a, b) => b.length - a.length).join('|');
const _esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** 「一群黑衣死士」→ [whole, '一群', '黑衣', '死士']；中间最多容 4 个汉字修饰。 */
export const VAGUE_PEOPLE_RE = new RegExp(
  `(${_alt(VAGUE_QUANTIFIERS).split('|').map(_esc).join('|')})([\\u4e00-\\u9fff]{0,4}?)(${_alt(PEOPLE_NOUNS).split('|').map(_esc).join('|')})`,
  'g',
);
export const VAGUE_BARE_RE = new RegExp(`(${_alt(VAGUE_BARE_PEOPLE).split('|').map(_esc).join('|')})`, 'g');

/** 点名数量写法：挑夫×3 / 3 名挑夫 / 人数：4 人 */
export const EXPLICIT_COUNT_RE = /(?:×\s*\d+|\d+\s*[名人位个])/;
export const ROLL_COUNT_RE = /人数[：:]\s*(\d+)\s*人/;

/** 只报「指向人」的命中；返回 [{word, mid, noun, whole}]，按出现顺序去重。 */
export function findVaguePeople(text) {
  const s = String(text ?? '');
  const out = [];
  const spans = [];
  VAGUE_PEOPLE_RE.lastIndex = 0;
  let m;
  while ((m = VAGUE_PEOPLE_RE.exec(s)) !== null) {
    out.push({ whole: m[0], word: m[1], mid: m[2], noun: m[3], bare: false });
    spans.push([m.index, m.index + m[0].length]);
    if (m[0].length === 0) VAGUE_PEOPLE_RE.lastIndex += 1;
  }
  VAGUE_BARE_RE.lastIndex = 0;
  while ((m = VAGUE_BARE_RE.exec(s)) !== null) {
    const a = m.index, b = a + m[0].length;
    // 已被「一群人 / 一群弟子」命中过就不再重复报
    if (!spans.some(([x, y]) => a >= x && b <= y)) {
      out.push({ whole: m[0], word: m[1], mid: '', noun: m[1], bare: true });
      spans.push([a, b]);
    }
    if (m[0].length === 0) VAGUE_BARE_RE.lastIndex += 1;
  }
  return out;
}

/** 把一段文字里的模糊人群写法改成显式数量；不改其它内容。 */
export function replaceVaguePeople(text, count) {
  const n = Math.max(1, parseInt(count, 10) || 3);
  let s = String(text ?? '');
  s = s.replace(VAGUE_PEOPLE_RE, (_all, word, mid, noun) => `${mid}${noun}×${n}`);
  s = s.replace(VAGUE_BARE_RE, () => `${n} 人`);
  return s;
}
