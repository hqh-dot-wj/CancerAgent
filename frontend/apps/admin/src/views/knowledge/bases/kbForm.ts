import type { KnowledgeBaseCreateIn, ParseMode } from '@/api/knowledge';
import { nameIssueText } from '@/components/iam/names';

/** 长度上限同后端 app/knowledge/schemas/bases.py */
export const KB_NAME_MAX_LENGTH = 128;
export const KB_DESCRIPTION_MAX_LENGTH = 512;
/** 列表搜索的关键词上限（后端 QUERY_MAX_LENGTH） */
export const KB_SEARCH_MAX_LENGTH = 128;

/** 解析模式，按界面上的顺序 */
export const PARSE_MODES: readonly ParseMode[] = ['auto', 'local', 'ocr'];

/** 新建弹窗的表单；分块策略、检索参数用后端默认值，到设置页再改 */
export interface KbCreateForm {
  name: string;
  description: string;
  spaceId: number | null;
  parseMode: ParseMode;
  allowExternalParse: boolean;
  ocrModel: string | null;
  rerankModel: string | null;
}

export function emptyCreateForm(): KbCreateForm {
  return {
    name: '',
    description: '',
    spaceId: null,
    parseMode: 'auto',
    allowExternalParse: false,
    ocrModel: null,
    rerankModel: null,
  };
}

/** 名称、描述的字段错误；没有问题时为空串 */
export interface KbTextErrors {
  name: string;
  description: string;
}

/** 名称、描述按 nameIssue 检查（描述可以换行） */
export function kbTextErrors(name: string, description: string): KbTextErrors {
  return {
    name: nameIssueText(name),
    description: nameIssueText(description, { multiline: true }),
  };
}

/** 描述留空等于没填：传 null */
export function descriptionValue(description: string): string | null {
  return description.trim() || null;
}

/** 每份文档最多处理的图片数，与后端默认值一致（knowledge-figures-v1.md 第 7 节） */
const FIGURE_MAX_DEFAULT = 50;

/**
 * 新建请求：显式带上「允许外发解析」，界面上开关的状态就是实际生效的值。
 * 图片理解新建时一律关闭，在设置页签里打开。
 * 不允许外发时不带 OCR 模型（选了也用不上）。
 */
export function createPayload(form: KbCreateForm): KnowledgeBaseCreateIn {
  return {
    name: form.name.trim(),
    description: descriptionValue(form.description),
    space_id: form.spaceId ?? 0,
    parse_mode: form.parseMode,
    allow_external_parse: form.allowExternalParse,
    ocr_model_or_route: form.allowExternalParse ? form.ocrModel : null,
    rerank_model_or_route: form.rerankModel,
    // 访问控制只在设置页签里改（knowledge-v1.md：本期只存不用），新建时取后端默认
    access_controlled: false,
    figure_mode: 'off',
    figure_max_per_document: FIGURE_MAX_DEFAULT,
  };
}
