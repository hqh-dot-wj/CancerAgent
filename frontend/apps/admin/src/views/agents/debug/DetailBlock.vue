<script setup lang="ts">
import { ArrowDown, ArrowUp } from '@element-plus/icons-vue';
import { ElButton, ElIcon } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import PlainText from '@/components/common/PlainText.vue';
import StatusTag from '@/components/common/StatusTag.vue';

/**
 * 详情里的一栏（admin-agent-v1.md 第 5.5 节），放在 dl 里：名称和内容。text 按原文等宽显示，别的内容放默认插槽；
 * 截断过的标「已截断」，名称旁边的放 extra 插槽。内容可能很长、又不是一眼要看的（foldable）先收起。
 */
const props = withDefaults(
  defineProps<{
    label: string;
    text?: string;
    truncated?: boolean;
    foldable?: boolean;
  }>(),
  { text: '', truncated: false, foldable: false },
);

defineSlots<{
  default?: () => unknown;
  extra?: () => unknown;
}>();

const { t } = useI18n();
const open = ref(!props.foldable);
</script>

<template>
  <div class="detail-block">
    <dt class="detail-block__label">
      <ElButton
        v-if="foldable"
        class="detail-block__toggle"
        link
        :aria-expanded="open"
        @click="open = !open"
      >
        <PlainText :text="label" />
        <ElIcon class="el-icon--right">
          <ArrowUp v-if="open" />
          <ArrowDown v-else />
        </ElIcon>
      </ElButton>
      <span v-else>{{ label }}</span>
      <StatusTag v-if="truncated" tone="warning" :label="t('agentRuns.steps.truncated')" />
      <slot name="extra" />
    </dt>
    <!-- 收起过的点开以后总有内容：空文件也要看得出是空的 -->
    <dd v-if="open && (text || foldable || $slots.default)" class="detail-block__value">
      <pre v-if="text || foldable" class="detail-block__pre"><PlainText :text="text" /></pre>
      <slot />
    </dd>
  </div>
</template>

<style scoped lang="scss">
.detail-block {
  display: grid;
  gap: 4px;
  min-width: 0;

  &__label {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  // 名称可能是一个很长的路径：能换行
  &__toggle {
    height: auto;
    font-size: inherit;
    line-height: 20px;
    text-align: left;
    overflow-wrap: anywhere;
    white-space: normal;
  }

  &__value {
    display: grid;
    gap: 6px;
    min-width: 0;
    margin: 0;
  }

  &__pre {
    max-height: 320px;
    padding: 6px 8px;
    margin: 0;
    overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }
}
</style>
