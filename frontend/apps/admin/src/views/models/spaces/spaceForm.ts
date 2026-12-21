import type { EmbeddingSpaceCreateIn, ModelOut } from '@/api/modelHub';

/**
 * 向量空间的表单默认值与请求体（纯函数）。取值范围同后端 EmbeddingSpaceCreateIn：
 * 维度 32 起，vector 最多 2000 维、halfvec 最多 4000 维（pgvector HNSW 索引的上限）。
 */

export type VectorType = EmbeddingSpaceCreateIn['vector_type'];

export const VECTOR_TYPES: readonly VectorType[] = ['vector', 'halfvec'];
export const NAME_MAX_LENGTH = 128;
export const VERSION_MAX_LENGTH = 64;
export const DIMS_MIN = 32;
/**
 * 维度留空时提交的值，同后端 EmbeddingSpaceCreateIn.dims 的默认值。
 * 后端目前不会探测维度，所以占位文字直接显示它，让留空的后果看得见。
 */
export const DEFAULT_DIMS = 1024;
const VECTOR_DIMS_MAX = 2000;
const HALFVEC_DIMS_MAX = 4000;
const DIMS_MAX: Readonly<Record<VectorType, number>> = {
  vector: VECTOR_DIMS_MAX,
  halfvec: HALFVEC_DIMS_MAX,
};
const DEFAULT_VERSION = 'v1';
const DEFAULT_INPUT_FORMAT = 'passage_query';
const EMBEDDING = 'embedding';
const ENABLED = 'enabled';

export interface SpaceForm {
  name: string;
  modelId: string;
  /** 为空时用 DEFAULT_DIMS */
  dims: number | null;
  vectorType: VectorType;
  modelVersion: string;
}

export function spaceFormOf(): SpaceForm {
  return { name: '', modelId: '', dims: null, vectorType: 'vector', modelVersion: DEFAULT_VERSION };
}

export function dimsMax(vectorType: VectorType): number {
  return DIMS_MAX[vectorType];
}

/** 能建空间的模型：向量类别且启用 */
export function embeddingModels(models: readonly ModelOut[]): ModelOut[] {
  return models.filter((model) => model.category === EMBEDDING && model.status === ENABLED);
}

export function spaceFormReady(form: SpaceForm): boolean {
  return form.name.trim() !== '' && form.modelId !== '' && form.modelVersion.trim() !== '';
}

/** 换类型后维度超出新上限时压回上限（vector 比 halfvec 的上限低） */
export function clampDims(dims: number | null, vectorType: VectorType): number | null {
  return dims === null ? null : Math.min(dims, dimsMax(vectorType));
}

export function spaceCreateInput(form: SpaceForm): EmbeddingSpaceCreateIn {
  return {
    name: form.name.trim(),
    model_id: form.modelId,
    dims: clampDims(form.dims, form.vectorType) ?? DEFAULT_DIMS,
    vector_type: form.vectorType,
    model_version: form.modelVersion.trim(),
    input_format: DEFAULT_INPUT_FORMAT,
  };
}
