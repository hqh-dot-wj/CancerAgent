/** 一次最多提交多少个术语（后端 TermsAddIn 的 maxItems） */
export const TERMS_PER_REQUEST_MAX = 200;

/** 换行，半角、全角逗号，顿号 */
const SEPARATORS = /[\r\n,，、]+/u;
const WHITESPACE = /\s+/gu;

/** 去重用的键：口径同后端 fold（NFKC、不分大小写、连续空白算一个） */
function termKey(term: string): string {
  return term.normalize('NFKC').toLowerCase().replace(WHITESPACE, ' ');
}

/**
 * 把输入框里的文字拆成术语：一行一个，或用逗号、顿号分隔；去掉首尾空白和空项，
 * 去重时保留第一次出现的写法。
 * @example splitTerms('RAG、rag\n向量库,') // ['RAG', '向量库']
 */
export function splitTerms(text: string): string[] {
  const seen = new Set<string>();
  const terms: string[] = [];
  for (const part of text.split(SEPARATORS)) {
    const term = part.trim();
    const key = termKey(term);
    if (term === '' || seen.has(key)) {
      continue;
    }
    seen.add(key);
    terms.push(term);
  }
  return terms;
}
