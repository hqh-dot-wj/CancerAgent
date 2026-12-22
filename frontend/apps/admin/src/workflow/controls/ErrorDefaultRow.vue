<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { jsonPointer } from '../dsl/graph';
import type { ConstValue, JsonValue } from '../dsl/types';
import { type DefaultField, defaultText, jsonTyped, parseDefault } from './errorPolicy';
import FieldDefaultInput from './FieldDefaultInput.vue';
import IssueFormItem from './IssueFormItem.vue';

/**
 * 「输出默认值」的一项（admin-agent-v1.md 第 4.10 节）：标签是输出名，控件按输出的类型给——
 * 文本、数字、是否、文本列表同字段声明的默认值；对象和别的数组写 JSON（失焦时解析，不合法、类型不对时
 * 就地标出，不发）；问题分类的 class_id 从类别里选。留空即 null（删掉这个键）。
 * 问题按 /error_policy/default_output/<输出名> 对上；输出里已经没有的旧键只能删。
 */
defineOptions({ name: 'ErrorDefaultRow' });

interface ClassChoice {
  readonly id: string;
  readonly name: string;
}

const props = withDefaults(
  defineProps<{
    nodeId: string;
    field: DefaultField;
    value?: JsonValue;
    /** 问题分类的 class_id：从这些类别里选；别的输出为 null */
    classes?: readonly ClassChoice[] | null;
  }>(),
  { value: undefined, classes: null },
);

const emit = defineEmits<{ update: [value: JsonValue | undefined] }>();

const JSON_MIN_ROWS = 2;
const JSON_MAX_ROWS = 8;
const JSON_AUTOSIZE = { minRows: JSON_MIN_ROWS, maxRows: JSON_MAX_ROWS };

const { t } = useI18n();
const pointer = computed(() => jsonPointer(['error_policy', 'default_output', props.field.name]));
const json = computed(() => props.classes === null && jsonTyped(props.field.type));
const constant = computed<ConstValue | null>(() =>
  props.value === undefined || props.value === null ? null : { value: props.value },
);
const classId = computed(() => (typeof props.value === 'string' ? props.value : ''));

const text = ref(defaultText(props.value));
const jsonError = ref('');

// 撤销、重做或别处改了值：原文跟着换，就地的错误清掉
watch(
  () => props.value,
  (value) => {
    text.value = defaultText(value);
    jsonError.value = '';
  },
);

function commitJson(): void {
  const parsed = parseDefault(text.value, props.field.type);
  if (!parsed.ok) {
    jsonError.value = t(`agentNodes.errorPolicy.${parsed.reason}`);
    return;
  }
  jsonError.value = '';
  emit('update', parsed.value);
}

function setConstant(next: ConstValue | null): void {
  emit('update', next === null ? undefined : next.value);
}

function setClass(id: unknown): void {
  emit('update', typeof id === 'string' && id !== '' ? id : undefined);
}
</script>

<template>
  <IssueFormItem :node-id="nodeId" :path="pointer" :label="field.name" :local-error="jsonError">
    <div class="error-default-row">
      <ElSelect
        v-if="classes"
        class="error-default-row__value"
        :model-value="classId"
        :placeholder="field.name"
        :aria-label="field.name"
        @update:model-value="setClass"
      >
        <ElOption
          v-for="item in classes"
          :key="item.id"
          :value="item.id"
          :label="item.name || item.id"
        />
      </ElSelect>
      <ElInput
        v-else-if="json"
        v-model="text"
        class="error-default-row__value is-json"
        type="textarea"
        :autosize="JSON_AUTOSIZE"
        :aria-label="field.name"
        @change="commitJson"
      />
      <FieldDefaultInput
        v-else-if="field.type"
        class="error-default-row__value"
        :type="field.type"
        :model-value="constant"
        :aria-label="field.name"
        @update:model-value="setConstant"
      />
      <ElButton
        v-if="field.extra"
        :icon="Delete"
        text
        :aria-label="t('agentNodes.errorPolicy.remove')"
        :title="t('agentNodes.errorPolicy.remove')"
        @click="emit('update', undefined)"
      />
    </div>
  </IssueFormItem>
</template>

<style scoped lang="scss">
.error-default-row {
  display: flex;
  gap: 4px;
  align-items: flex-start;
  width: 100%;

  &__value {
    flex: 1;
    min-width: 0;

    &.is-json :deep(.el-textarea__inner) {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
    }
  }

  :deep(.el-input-number),
  :deep(.el-select) {
    width: 100%;
  }
}
</style>
