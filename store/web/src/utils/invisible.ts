/**
 * 显示名里不能有的字符，和后端的规则一致：控制、格式（零宽、双向控制）、行段分隔、私用区、单独的代理码位，
 * 以及算作字母、显示出来却是空的填充符
 */
const INVISIBLE = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Co}\p{Cs}\u034F\u115F\u1160\u3164\uFFA0]/u;

/**
 * 包里的文本另外算上默认不显示的字符（变体选择符、填充符等）：看不见，但能用来藏内容。
 * 本来就有用的不算：换行、制表，紧跟在表情（含 #、*、数字，它们能组成键帽）后面的一个变体选择符，
 * 两边都是表情的连字符 U+200D（几个表情拼成一个时用）。
 */
const HIDDEN =
  /(?!\n|\t|(?<=\p{Emoji})[\uFE0E\uFE0F]|(?<=\p{Extended_Pictographic}(?:\uFE0F|\p{Emoji_Modifier})?)\u200D\p{Extended_Pictographic})[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Co}\p{Cs}\p{Default_Ignorable_Code_Point}]/gu;

const HEX = 16;
const CODE_POINT_LENGTH = 4;

export function hasInvisible(value: string): boolean {
  return INVISIBLE.test(value);
}

function mark(char: string): string {
  const hex = (char.codePointAt(0) ?? 0).toString(HEX).toUpperCase();
  return `[U+${hex.padStart(CODE_POINT_LENGTH, '0')}]`;
}

/**
 * 把包里的文本变成能放心看的样子：看不见的字符换成 [U+202E] 这样的记号，免得审核员看到的和
 * 实际执行的不一样；换行统一成 \n。单独的 \r 既留记号也换行：Python 把它当换行，
 * 检查报告和差异里的行号也这样数。
 */
export function revealInvisible(text: string): string {
  return text
    .replaceAll('\r\n', '\n')
    .replaceAll('\r', `${mark('\r')}\n`)
    .replace(HIDDEN, mark);
}
