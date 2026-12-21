import { problemCode } from '@agent-platform/api-client';
import type { KnowledgeBaseCreateIn, KnowledgeBaseOut, ParseMode } from '@/api/knowledge';
import { nameIssueText } from '@/components/iam/names';

/** 长度上限同后端 app/knowledge/schemas/bases.py */
export const KB_NAME_MAX_LENGTH = 128;
export const KB_DESCRIPTION_MAX_LENGTH = 512;
/** 列表搜索的关键词上限（后端 QUERY_MAX_LENGTH） */
export const KB_SEARCH_MAX_LENGTH = 128;

/** 解析模式，按界面上的顺序 */
export const PARSE_MODES: readonly ParseMode[] = ['auto', 'local', 'ocr'];

/** 图片理解：off 不识别图片，describe 发给视觉模型生成描述 */
export type FigureMode = KnowledgeBaseOut['figure_mode'];

/** 每份文档最多处理的图片数：范围、默认值同后端（knowledge-figures-v1.md 第 7 节） */
export const FIGURE_MAX_LOWER = 1;
export const FIGURE_MAX_UPPER = 500;
export const FIGURE_MAX_DEFAULT = 50;

/** 视觉模型不合格的两种拒绝，挂在视觉模型下面；FIGURE_REQUIRES_EXTERNAL_PARSE 照常提示 */
const FIGURE_MODEL_CODES: ReadonlySet<string> = new Set([
  'FIGURE_MODEL_REQUIRED',
  'FIGURE_MODEL_NOT_VISION',
]);

export function isFigureModelProblem(error: unknown): boolean {
  const code = problemCode(error);
  return code !== undefined && FIGURE_MODEL_CODES.has(code);
}

/** 新建弹窗的表单；分块策略、检索参数用后端默认值，到设置页再改 */
export interface KbCreateForm {
  name: string;
  description: string;
  spaceId: number | null;
  parseMode: ParseMode;
  allowExternalParse: boolean;
  ocrModel: string | null;
  figureMode: FigureMode;
  figureModel: string | null;
  figureMax: number;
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
    figureMode: 'off',
    figureModel: null,
    figureMax: FIGURE_MAX_DEFAULT,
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

type FigurePayload = Pick<
  KnowledgeBaseCreateIn,
  'figure_mode' | 'figure_model_or_route' | 'figure_max_per_document'
>;

/** 图片理解只在允许外发时才能开（后端 FIGURE_REQUIRES_EXTERNAL_PARSE）；关着时不带模型 */
function figurePayload(form: KbCreateForm): FigurePayload {
  const describe = form.allowExternalParse && form.figureMode === 'describe';
  return {
    figure_mode: describe ? 'describe' : 'off',
    figure_model_or_route: describe ? form.figureModel : null,
    figure_max_per_document: form.figureMax,
  };
}

/**
 * 新建请求：显式带上「允许外发解析」，界面上开关的状态就是实际生效的值。
 * 不允许外发时不带 OCR 模型（选了也用不上），图片理解也一律关闭。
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
    ...figurePayload(form),
  };
}
