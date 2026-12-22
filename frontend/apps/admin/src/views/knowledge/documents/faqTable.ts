/**
 * 问答导入的表格解析（knowledge-admin-v2.md 第 5.2 节）：从 Excel 复制出来的制表符分隔文本、CSV 文件，
 * 都在浏览器里解析成问答草稿，交给导入弹窗预览、逐行改。不支持 xlsx（第 10 节第 3 条）。
 */
import { PARAGRAPH_QUESTION_MAX_LENGTH } from '@/api/knowledgeParagraphs';
import { CATEGORY_MAX_LENGTH, MAX_PARAGRAPH_CHARS, SIMILAR_QUESTIONS_MAX } from '../limits';

/** 一条问答草稿，字段按后端上限截好 */
export interface FaqDraft {
  question: string;
  answer: string;
  similar: string[];
  category: string;
}

export type FaqColumn = 'question' | 'answer' | 'similar' | 'category';

type ColumnMap = Partial<Record<FaqColumn, number>>;

/** 没有表头时的列序 */
const FAQ_COLUMNS: readonly FaqColumn[] = ['question', 'answer', 'similar', 'category'];

/** 认得的表头（去空白、不分大小写） */
const HEADER_ALIASES: Readonly<Record<FaqColumn, readonly string[]>> = {
  question: ['问题', '标准问题', 'question', 'q'],
  answer: ['答案', '标准答案', '回答', 'answer', 'a'],
  similar: ['相似问法', '相似问题', 'similar', 'similar questions', 'similar phrasings'],
  category: ['分类', '类别', 'category'],
};

const QUOTE = '"';
const TAB = '\t';
const COMMA = ',';
const SEMICOLON = ';';
const LINE_BREAKS = /\r\n?/g;
const HEADER_SPACES = /[\s_]+/g;
/** 一个单元格里的多条相似问法：换行或竖线分隔 */
const SIMILAR_SEPARATORS = /[\n|｜]+/u;

/** 从 start（开引号之后）读到闭引号；两个连续的双引号表示一个。返回内容和闭引号之后的位置 */
function readQuoted(text: string, start: number): [string, number] {
  let value = '';
  let index = start;
  while (index < text.length) {
    const char = text.charAt(index);
    if (char !== QUOTE) {
      value += char;
      index += 1;
    } else if (text.charAt(index + 1) === QUOTE) {
      value += QUOTE;
      index += 2;
    } else {
      return [value, index + 1];
    }
  }
  return [value, index];
}

/**
 * 按分隔符拆成二维表。单元格可以用双引号包起来，里面可以有分隔符和换行（Excel 复制多行单元格就是这样）；
 * 行尾的 CRLF、CR 都按换行算。
 */
export function parseDelimited(text: string, delimiter: string): string[][] {
  const source = text.replace(LINE_BREAKS, '\n');
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let index = 0;
  while (index < source.length) {
    const char = source.charAt(index);
    if (char === QUOTE && cell === '') {
      [cell, index] = readQuoted(source, index + 1);
      continue;
    }
    if (char === delimiter || char === '\n') {
      row.push(cell);
      cell = '';
    } else {
      cell += char;
    }
    if (char === '\n') {
      rows.push(row);
      row = [];
    }
    index += 1;
  }
  if (cell !== '' || row.length > 0) {
    rows.push([...row, cell]);
  }
  return rows;
}

function count(text: string, char: string): number {
  return text.split(char).length - 1;
}

/** 看第一行：有制表符按制表符；否则分号比逗号多时按分号（部分地区的 Excel 导出），其余按逗号 */
export function detectDelimiter(text: string): string {
  const firstLine = text.split('\n', 1)[0] ?? '';
  if (firstLine.includes(TAB)) {
    return TAB;
  }
  return count(firstLine, SEMICOLON) > count(firstLine, COMMA) ? SEMICOLON : COMMA;
}

function headerName(cell: string): string {
  return cell.trim().toLowerCase().replace(HEADER_SPACES, ' ');
}

/** 第一行能认出问题、答案两列时当表头，返回各列的位置；否则返回 undefined */
export function headerColumns(row: readonly string[]): ColumnMap | undefined {
  const map: ColumnMap = {};
  row.forEach((cell, index) => {
    const name = headerName(cell);
    const column = FAQ_COLUMNS.find((key) => HEADER_ALIASES[key].includes(name));
    if (column && map[column] === undefined) {
      map[column] = index;
    }
  });
  return map.question !== undefined && map.answer !== undefined ? map : undefined;
}

const POSITIONAL: ColumnMap = Object.fromEntries(FAQ_COLUMNS.map((key, index) => [key, index]));

function cellOf(row: readonly string[], columns: ColumnMap, key: FaqColumn): string {
  const index = columns[key];
  return index === undefined ? '' : (row[index] ?? '').trim();
}

/** 相似问法：去空白、去重，单条和条数按后端上限截 */
export function splitSimilar(cell: string): string[] {
  const items = cell
    .split(SIMILAR_SEPARATORS)
    .map((item) => item.trim().slice(0, PARAGRAPH_QUESTION_MAX_LENGTH))
    .filter((item) => item !== '');
  return [...new Set(items)].slice(0, SIMILAR_QUESTIONS_MAX);
}

function draftOf(row: readonly string[], columns: ColumnMap): FaqDraft {
  return {
    question: cellOf(row, columns, 'question').slice(0, PARAGRAPH_QUESTION_MAX_LENGTH),
    answer: cellOf(row, columns, 'answer').slice(0, MAX_PARAGRAPH_CHARS),
    similar: splitSimilar(cellOf(row, columns, 'similar')),
    category: cellOf(row, columns, 'category').slice(0, CATEGORY_MAX_LENGTH),
  };
}

/**
 * 表格转成问答草稿：第一行是表头时按表头找列，否则按「问题、答案、相似问法、分类」的列序。
 * 问题、答案都空的行（空行）跳过；只缺一样的留着，在预览里补。
 */
export function faqDrafts(text: string): FaqDraft[] {
  const table = parseDelimited(text, detectDelimiter(text));
  const header = table[0] ? headerColumns(table[0]) : undefined;
  const body = header ? table.slice(1) : table;
  return body
    .map((row) => draftOf(row, header ?? POSITIONAL))
    .filter((draft) => draft.question !== '' || draft.answer !== '');
}

/** CSV 文件的文字：先按 UTF-8（去掉 BOM）读，不是合法 UTF-8 时按 GB18030（中文 Excel 默认另存的编码） */
export function decodeCsv(bytes: ArrayBuffer): string {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder('gb18030').decode(bytes);
  }
}

/** 把新解析的接在已有的非空行后面，总数到 max 为止；truncated 表示有被丢掉的 */
export function appendRows<T>(
  existing: readonly T[],
  incoming: readonly T[],
  options: { isBlank: (row: T) => boolean; max: number },
): { rows: T[]; truncated: boolean } {
  const merged = [...existing.filter((row) => !options.isBlank(row)), ...incoming];
  return { rows: merged.slice(0, options.max), truncated: merged.length > options.max };
}
