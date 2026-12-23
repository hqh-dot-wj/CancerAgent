import { json } from '@codemirror/lang-json';
import { python } from '@codemirror/lang-python';
import type { Extension } from '@codemirror/state';

/** 代码编辑器支持的语言：语法和 Tab 缩进的宽度（Python 4 个空格，JSON 2 个） */
export type CodeLanguage = 'python' | 'json';

interface LanguageSetup {
  extension: () => Extension;
  indent: string;
}

export const LANGUAGES: Readonly<Record<CodeLanguage, LanguageSetup>> = {
  python: { extension: python, indent: '    ' },
  json: { extension: json, indent: '  ' },
};
