<script setup lang="ts">
import type { components } from '@agent-platform/api-client';
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import PlainText from '@/components/common/PlainText.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import PendingCard from './PendingCard.vue';
import { scriptRequestOf } from './scriptRequest';
import ScriptRequestView from './ScriptRequestView.vue';
import { useCountdown } from './useCountdown';

/**
 * 工具确认卡片（admin-agent-v1.md 第 5.7 节）：「工具名 / 操作的标题」和操作名、参数（格式化的 JSON，原样显示，不截断）、
 * 剩余时间。卡片本身就是确认，不再弹二次确认框；有副作用时「执行」是 danger，「有副作用」紧贴按钮。
 * 技能的脚本（store-v1.md 10.4）：「工具名 / 脚本名」、脚本的说明、命令行参数、要写入的文件和全部内容。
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
const isScript = computed(() => Boolean(tool.value.skill));
const script = computed(() => (isScript.value ? scriptRequestOf(tool.value.arguments) : null));
const heading = computed(() => {
  const { title, operation, tool_name: toolName, skill } = tool.value;
  const name = isScript.value ? operation : title || operation;
  const owner = toolName || skill;
  return owner ? `${owner} / ${name}` : name;
});
// 标题里是操作的标题时，旁边写操作名；脚本的标题里已经是脚本名
const code = computed(() => {
  const { title, operation } = tool.value;
  return !isScript.value && title && title !== operation ? operation : '';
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
      <code v-if="code" class="confirmation-card__operation">{{ code }}</code>
    </template>
    <p v-if="isScript && tool.description" class="confirmation-card__description">
      {{ tool.description }}
    </p>
    <ScriptRequestView v-if="script" :request="script" />
    <pre v-else class="confirmation-card__args"><PlainText :text="args" /></pre>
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

  &__description {
    margin: 0;
    font-size: 13px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
    overflow-wrap: anywhere;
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
