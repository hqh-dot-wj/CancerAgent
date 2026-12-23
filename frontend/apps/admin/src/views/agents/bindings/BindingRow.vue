<script setup lang="ts">
import { ElButton, ElCheckbox } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolBindingOut } from '@/api/toolBindings';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import { confirmLevel, isSkill, toolUsable } from './bindingForm';

/**
 * 绑定列表的一行：勾选框、工具名（别名在旁边）、启用的操作数（技能是脚本数）、是否需要确认、工具的状态，
 * 函数工具、技能的绑定缺必填配置时标「缺配置」（executor-v1.md 10.4），有 edit 时加编辑、删除。
 * 工具停用、已吊销或绑定已删除时不能勾上，已勾上的可以取消；勾满 10 个后没勾的也不能再勾。
 */
defineOptions({ name: 'BindingRow' });

const props = withDefaults(
  defineProps<{
    id: string;
    /** 列表里没有（已删除）时为 null */
    binding: ToolBindingOut | null;
    checked: boolean;
    /** 已经勾满 */
    full?: boolean;
    editable: boolean;
    /** 所在表单只读 */
    disabled: boolean;
    onRemove: (binding: ToolBindingOut) => Promise<void>;
  }>(),
  { full: false },
);

const emit = defineEmits<{
  toggle: [checked: boolean];
  edit: [binding: ToolBindingOut];
}>();

interface Status {
  tone: StatusTone;
  label: string;
}

const { t } = useI18n();
const name = computed(() => props.binding?.tool.name ?? props.id);
const usable = computed(() => props.binding !== null && toolUsable(props.binding));
const checkDisabled = computed(
  () => props.disabled || (!props.checked && (!usable.value || props.full)),
);
const countText = computed(() => {
  const { binding } = props;
  if (!binding) {
    return '';
  }
  const key = isSkill(binding.tool)
    ? 'agentTools.bindings.scripts'
    : 'agentTools.bindings.operations';
  return t(key, { count: binding.operations.length });
});
const configMissing = computed(() => (props.binding?.function_config?.missing.length ?? 0) > 0);
const confirmText = computed(() => {
  const level = props.binding ? confirmLevel(props.binding) : 'none';
  if (level === 'none') {
    return '';
  }
  return t(level === 'all' ? 'agentTools.bindings.confirmAll' : 'agentTools.bindings.confirmSome');
});
const status = computed<Status | null>(() => {
  if (!props.binding) {
    // 空串是手写的图留下的，问题（必填）显示在行下
    return props.id ? { tone: 'danger', label: t('agentTools.bindings.missing') } : null;
  }
  const value = props.binding.tool.status;
  if (value === 'enabled') {
    return null;
  }
  const tone: StatusTone = value === 'revoked' ? 'danger' : 'info';
  return { tone, label: t(`agentTools.bindings.status.${value}`) };
});
</script>

<template>
  <div class="binding-row">
    <ElCheckbox
      class="binding-row__check"
      :model-value="checked"
      :disabled="checkDisabled || undefined"
      :aria-label="name"
      @update:model-value="emit('toggle', Boolean($event))"
    >
      <span class="binding-row__name">{{ name }}</span>
      <span v-if="binding" class="binding-row__alias">{{ binding.alias }}</span>
    </ElCheckbox>
    <span class="binding-row__meta">
      <span v-if="countText" class="binding-row__count">{{ countText }}</span>
      <StatusTag v-if="confirmText" tone="warning" :label="confirmText" />
      <StatusTag
        v-if="configMissing"
        tone="warning"
        :label="t('agentTools.bindings.configMissing')"
      />
      <StatusTag v-if="status" :tone="status.tone" :label="status.label" />
    </span>
    <span v-if="editable && binding" class="binding-row__actions">
      <ElButton
        link
        type="primary"
        :disabled="disabled || undefined"
        @click="emit('edit', binding)"
      >
        {{ t('agentTools.bindings.edit') }}
      </ElButton>
      <ConfirmAction
        :label="t('agentTools.bindings.remove')"
        :message="t('agentTools.bindings.removeConfirm')"
        type="danger"
        link
        :disabled="disabled"
        @confirm="onRemove(binding)"
      />
    </span>
  </div>
</template>

<style scoped lang="scss">
.binding-row {
  display: flex;
  gap: 12px;
  align-items: center;
  width: 100%;
  min-height: 32px;

  &__check {
    flex: 1;
    min-width: 0;
    margin-right: 0;
  }

  &__name {
    color: var(--ap-text-primary);
  }

  &__alias {
    margin-left: 6px;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__meta {
    display: flex;
    flex-shrink: 0;
    gap: 8px;
    align-items: center;
  }

  &__count {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__actions {
    display: flex;
    flex-shrink: 0;
    gap: 4px;
    align-items: center;
  }
}
</style>
