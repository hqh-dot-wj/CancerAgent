<script setup lang="ts">
import { ElInputNumber, ElOption, ElSelect, useFormDisabled } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelCapability } from '@/api/modelHub';
import { ModelTargetSelect, useTargetCatalog } from '@/components/model';
import { type ConfigPath, configPointer, type GraphOp } from '../dsl/graph';
import type { ModelParams, ModelSelection } from '../dsl/types';
import { REASONING_EFFORTS, TEMPERATURE, TOP_P } from './bounds';
import FallbackModelSelect from './FallbackModelSelect.vue';
import { configOp } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';
import { targetOutputsJson, targetSelectable, targetSupports } from './modelChoices';

/**
 * 模型选择（admin-agent-v1.md 第 3.3、4.5 节）：模型或路由（category 为 llm），温度、Top P、推理强度，
 * 以及备用模型（多选，最多 3 个；不给 fallbacks 时不出现，如问题分类）。推理强度只在所选模型有
 * reasoning 能力时出现（已经填了的照样显示，好让人清掉）。所选的模型不在选项里时
 * （没有使用权、停用、删了）照样保留、显示原文，控件标红。
 * 字段在 config 里的位置各节点都一样：model、fallback_models。
 */
defineOptions({ name: 'ModelField' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    model?: ModelSelection;
    fallbacks?: readonly string[];
    /** 绑了工具（M2.3）时要 tool_call */
    capability?: ModelCapability;
    /** 还要能出结构化结果（技能节点的结构化输出）；备用模型不按它筛，技能节点没有备用模型 */
    jsonOutput?: boolean;
  }>(),
  { model: undefined, fallbacks: undefined, capability: undefined, jsonOutput: false },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const MODEL_PATH: ConfigPath = ['model', 'model_or_route'];
const FALLBACK_PATH: ConfigPath = ['fallback_models'];
const REASONING = 'reasoning';

type ParamKey = 'temperature' | 'top_p' | 'reasoning_effort';

const { t } = useI18n();
const catalog = useTargetCatalog();
/** ModelTargetSelect 总是把自己的 disabled（默认 false）传给 ElSelect，盖过所在 ElForm 的禁用，这里按表单传 */
const formDisabled = useFormDisabled();
const target = computed(() => props.model?.model_or_route ?? null);
const params = computed<ModelParams>(() => props.model?.params ?? {});

/** 目录还在加载、或加载失败时不标红 */
const ready = computed(() => !catalog.loading && !catalog.failed);
const unusable = computed(() => ready.value && target.value !== null && !selectable(target.value));
const reasoningShown = computed(
  () =>
    (target.value !== null && targetSupports(target.value, REASONING, catalog)) ||
    params.value.reasoning_effort != null,
);

function outputsJson(value: string): boolean {
  return targetOutputsJson(value, catalog);
}

function selectable(value: string): boolean {
  return (
    targetSelectable(value, catalog, props.capability) && (!props.jsonOutput || outputsJson(value))
  );
}

function paramPath(key: ParamKey): ConfigPath {
  return ['model', 'params', key];
}

function apply(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.nodeId, path, value));
}

/** 换成没有推理能力的模型时，顺手清掉推理强度 */
function setTarget(value: string | null): void {
  apply(MODEL_PATH, value);
  const keeps = value !== null && targetSupports(value, REASONING, catalog);
  if (params.value.reasoning_effort != null && !keeps) {
    apply(paramPath('reasoning_effort'), null);
  }
}

function setParam(key: ParamKey, value: unknown): void {
  apply(paramPath(key), value === undefined || value === '' ? null : value);
}
</script>

<template>
  <div class="model-field">
    <IssueFormItem
      :node-id="nodeId"
      :path="configPointer(MODEL_PATH)"
      :label="t('agentNodes.fields.model')"
    >
      <ModelTargetSelect
        :model-value="target"
        class="model-field__target"
        :class="{ 'is-unusable': unusable }"
        category="llm"
        :disabled="formDisabled"
        :capability="capability"
        :accept="jsonOutput ? outputsJson : undefined"
        :placeholder="t('agentNodes.fields.model')"
        @update:model-value="setTarget"
      />
    </IssueFormItem>
    <div class="model-field__params">
      <IssueFormItem
        :node-id="nodeId"
        :path="configPointer(paramPath('temperature'))"
        :label="t('agentNodes.fields.temperature')"
      >
        <ElInputNumber
          :model-value="params.temperature ?? null"
          v-bind="TEMPERATURE"
          :value-on-clear="null"
          :placeholder="t('agentNodes.values.default')"
          :aria-label="t('agentNodes.fields.temperature')"
          controls-position="right"
          @change="setParam('temperature', $event)"
        />
      </IssueFormItem>
      <IssueFormItem
        :node-id="nodeId"
        :path="configPointer(paramPath('top_p'))"
        :label="t('agentNodes.fields.topP')"
      >
        <ElInputNumber
          :model-value="params.top_p ?? null"
          v-bind="TOP_P"
          :value-on-clear="null"
          :placeholder="t('agentNodes.values.default')"
          :aria-label="t('agentNodes.fields.topP')"
          controls-position="right"
          @change="setParam('top_p', $event)"
        />
      </IssueFormItem>
      <IssueFormItem
        v-if="reasoningShown"
        :node-id="nodeId"
        :path="configPointer(paramPath('reasoning_effort'))"
        :label="t('agentNodes.fields.reasoningEffort')"
      >
        <ElSelect
          :model-value="params.reasoning_effort ?? ''"
          clearable
          :placeholder="t('agentNodes.values.default')"
          :aria-label="t('agentNodes.fields.reasoningEffort')"
          @update:model-value="setParam('reasoning_effort', $event)"
        >
          <ElOption
            v-for="effort in REASONING_EFFORTS"
            :key="effort"
            :value="effort"
            :label="t(`agentNodes.reasoning.${effort}`)"
          />
        </ElSelect>
      </IssueFormItem>
    </div>
    <IssueFormItem
      v-if="fallbacks"
      :node-id="nodeId"
      :path="configPointer(FALLBACK_PATH)"
      :label="t('agentNodes.fields.fallbackModels')"
    >
      <FallbackModelSelect
        :model-value="fallbacks"
        :primary="target"
        :capability="capability"
        :placeholder="t('agentNodes.fields.fallbackModels')"
        @update:model-value="apply(FALLBACK_PATH, $event)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.model-field {
  &__target {
    width: 100%;

    &.is-unusable {
      --el-border-color: var(--el-color-danger);
      --el-border-color-hover: var(--el-color-danger);
    }
  }

  &__params {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 0 16px;

    :deep(.el-input-number),
    :deep(.el-select) {
      width: 100%;
    }
  }
}
</style>
