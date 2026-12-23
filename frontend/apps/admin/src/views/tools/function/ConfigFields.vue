<script setup lang="ts">
import { ElFormItem, ElInput, ElInputNumber, ElSwitch } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  CONFIG_STRING_MAX_LENGTH,
  type ConfigDraft,
  type ConfigEdit,
  type ConfigItem,
  type ConfigValue,
  missingNames,
  scalarOf,
} from './configForm';

/**
 * 按 config_schema 生成的配置项（executor-v1.md 10.4），放在调用方的 ElForm 里：工具级的配置卡片、
 * 绑定弹窗、试运行共用。标签是 title，必填的带星号；密钥是密码框，占位文字是已填的那个的提示。
 * 接口说缺的（missing）、表单上又还没填的，字段下标「未填写」。非密钥项的占位文字是默认值，没有时是说明。
 * 改动按项 emit edit，由调用方用 withConfigEdit 写回表单（同一轮里连着改几项也不会互相盖掉）。
 */
defineOptions({ name: 'ConfigFields' });

const props = withDefaults(
  defineProps<{
    draft: ConfigDraft;
    items: readonly ConfigItem[];
    /** 已填的密钥的提示 */
    hints?: Readonly<Record<string, string>>;
    missing?: readonly string[];
    /** 按配置项名的问题（本地查的、接口 issues 里的） */
    errors?: Readonly<Record<string, string>>;
  }>(),
  { hints: () => ({}), missing: () => [], errors: () => ({}) },
);

const emit = defineEmits<{ edit: [edit: ConfigEdit] }>();

const { t } = useI18n();
const unfilled = computed(() => missingNames(props.items, props.draft, props.missing));

function setValue(item: ConfigItem, value: unknown): void {
  const next: ConfigValue | null =
    item.kind === 'string' ? String(value ?? '') : scalarOf(value, item.kind);
  emit('edit', { kind: 'value', name: item.name, value: next });
}

function setSecret(item: ConfigItem, value: string): void {
  emit('edit', { kind: 'secret', name: item.name, value });
}

function numberOf(item: ConfigItem): number | null {
  const value = props.draft.values[item.name];
  return typeof value === 'number' ? value : null;
}

function textOf(item: ConfigItem): string {
  const value = props.draft.values[item.name];
  return typeof value === 'string' ? value : '';
}

function errorOf(item: ConfigItem): string {
  const error = props.errors[item.name];
  if (error) {
    return error;
  }
  return unfilled.value.includes(item.name) ? t('tools.function.config.missing') : '';
}

function placeholderOf(item: ConfigItem): string {
  if (item.secret) {
    return props.hints[item.name] ?? '';
  }
  return item.defaultValue === null ? item.description : String(item.defaultValue);
}
</script>

<template>
  <ElFormItem
    v-for="item in items"
    :key="item.name"
    class="config-fields__item"
    :label="item.label"
    :required="item.required"
    :error="errorOf(item)"
  >
    <ElSwitch
      v-if="item.kind === 'boolean'"
      :model-value="draft.values[item.name] === true"
      :name="item.name"
      :aria-label="item.label"
      @update:model-value="setValue(item, $event)"
    />
    <ElInputNumber
      v-else-if="item.kind !== 'string'"
      :model-value="numberOf(item)"
      :name="item.name"
      :aria-label="item.label"
      :placeholder="placeholderOf(item)"
      :precision="item.kind === 'integer' ? 0 : undefined"
      :value-on-clear="null"
      controls-position="right"
      @update:model-value="setValue(item, $event)"
    />
    <ElInput
      v-else-if="item.secret"
      :model-value="draft.secrets[item.name] ?? ''"
      :name="item.name"
      :aria-label="item.label"
      type="password"
      show-password
      autocomplete="new-password"
      :placeholder="placeholderOf(item)"
      :maxlength="CONFIG_STRING_MAX_LENGTH"
      @update:model-value="setSecret(item, $event)"
    />
    <ElInput
      v-else
      :model-value="textOf(item)"
      :name="item.name"
      :aria-label="item.label"
      autocomplete="off"
      :placeholder="placeholderOf(item)"
      :maxlength="CONFIG_STRING_MAX_LENGTH"
      @update:model-value="setValue(item, $event)"
    />
  </ElFormItem>
</template>
