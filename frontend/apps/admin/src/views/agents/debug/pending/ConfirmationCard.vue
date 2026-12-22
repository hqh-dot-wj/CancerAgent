<script setup lang="ts">
import type { components } from '@agent-platform/api-client';
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import PendingCard from './PendingCard.vue';
import { useCountdown } from './useCountdown';

/**
 * 工具确认卡片（admin-agent-v1.md 第 5.7 节）：「工具名 / 操作的标题」和操作名、参数（格式化的 JSON，原样显示，不截断）、
 * 剩余时间。卡片本身就是确认，不再弹二次确认框；有副作用时「执行」是 danger，「有副作用」紧贴按钮。
 */
const props = defineProps<{
  item: components['schemas']['ToolConfirmationItem'];
  /** 409 以后：已超时或在别处处理过 */
  closed: boolean;
  /** 这一项正在提交 */
  busy: boolean;
  /** 有一项正在提交：按钮都不可点 */
  locked: boolean;
}>();

const emit = defineEmits<{ decide: [approved: boolean] }>();

const { t } = useI18n();
const countdown = useCountdown(() => props.item.deadline_at);
const pressed = ref<boolean | null>(null);
const tool = computed(() => props.item.tool);
const args = computed(() => JSON.stringify(tool.value.arguments, null, 2));
const heading = computed(() => {
  const name = tool.value.title || tool.value.operation;
  return tool.value.tool_name ? `${tool.value.tool_name} / ${name}` : name;
});
const disabled = computed(() => props.locked || countdown.expired);

function decide(approved: boolean): void {
  pressed.value = approved;
  emit('decide', approved);
}
</script>

<template>
  <PendingCard
    class="confirmation-card"
    :deadline="item.deadline_at"
    :countdown="countdown"
    :closed="closed"
  >
    <template #title>
      <span>{{ heading }}</span>
      <code v-if="tool.title && tool.title !== tool.operation" class="confirmation-card__operation">
        {{ tool.operation }}
      </code>
    </template>
    <pre class="confirmation-card__args">{{ args }}</pre>
    <template #actions>
      <StatusTag
        v-if="tool.side_effect"
        tone="warning"
        :label="t('agentRuns.pending.sideEffect')"
      />
      <ElButton :disabled="disabled" :loading="busy && pressed === false" @click="decide(false)">
        {{ t('agentRuns.pending.reject') }}
      </ElButton>
      <ElButton
        :type="tool.side_effect ? 'danger' : 'primary'"
        :disabled="disabled"
        :loading="busy && pressed === true"
        @click="decide(true)"
      >
        {{ t('agentRuns.pending.approve') }}
      </ElButton>
    </template>
  </PendingCard>
</template>

<style scoped lang="scss">
.confirmation-card {
  &__operation {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    font-weight: 400;
    color: var(--ap-text-secondary);
  }

  &__args {
    padding: 8px 10px;
    margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }
}
</style>
