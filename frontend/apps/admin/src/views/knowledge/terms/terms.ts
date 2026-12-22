/** 一次最多提交多少个术语（后端 TermsAddIn 的 maxItems） */
export const TERMS_PER_REQUEST_MAX = 200;

/** 单条术语最多绑多少个同义词（后端 TermUpdateIn 的 maxItems，即 text/terms.py 的 MAX_SYNONYMS_PER_TERM） */
export const TERM_SYNONYMS_MAX = 16;

const LINE_BREAKS = /[\r\n]+/u;
/** 半角、全角逗号，顿号 */
const INLINE_SEPARATORS = /[,，、]+/u;
/** 半角、全角等号：后端先把全角折成半角再拆主词和同义词，两边口径一致 */
const SYNONYM_ASSIGN = /[=＝]/u;
const WHITESPACE = /\s+/gu;

/** 去重用的键：口径同后端 fold（NFKC、不分大小写、连续空白算一个） */
function termKey(term: string): string {
  return term.normalize('NFKC').toLowerCase().replace(WHITESPACE, ' ');
}

function entryHeadKey(entry: string): string {
  const [head = ''] = entry.split(SYNONYM_ASSIGN, 1);
  const trimmed = head.trim();
  return termKey(trimmed === '' ? entry : trimmed);
}

/**
 * 把输入框里的文字拆成术语条目：
 * - 含 `=` / `＝` 的行按「主词 = 同义词1, 同义词2」整行保留，供后端一次性解析主词与同义词；
 * - 普通行支持逗号、顿号分隔多个术语；去掉首尾空白和空项，按主词 fold 去重。
 */
export function splitTerms(text: string): string[] {
  const seen = new Set<string>();
  const terms: string[] = [];
  for (const rawLine of text.split(LINE_BREAKS)) {
    const line = rawLine.trim();
    if (line === '') {
      continue;
    }
    const candidates = SYNONYM_ASSIGN.test(line) ? [line] : line.split(INLINE_SEPARATORS);
    for (const part of candidates) {
      const entry = part.trim();
      if (entry === '') {
        continue;
      }
      const key = entryHeadKey(entry);
      if (seen.has(key)) {
        continue;
      }
      seen.add(key);
      terms.push(entry);
    }
  }
  return terms;
}
