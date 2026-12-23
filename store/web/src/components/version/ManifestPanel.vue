<script setup lang="ts">
import { ElDescriptions, ElDescriptionsItem } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { EMPTY_VALUE } from '@/utils/format';
import { revealInvisible } from '@/utils/invisible';
import CodeView from './CodeView.vue';

/** 清单：几项要点，下面是整份 JSON。都是包作者写的，只当文字显示，主页地址也不做成链接 */
const props = defineProps<{
  manifest: Readonly<Record<string, unknown>>;
}>();

const INDENT = 2;

const { t } = useI18n();
const source = computed(() => JSON.stringify(props.manifest, null, INDENT));
const runtime = computed(() => {
  const value = props.manifest.runtime;
  return typeof value === 'object' && value !== null && 'base' in value ? value.base : undefined;
});
const facts = computed(() => [
  { label: t('manifest.license'), value: textOf(props.manifest.license) },
  { label: t('manifest.platform'), value: textOf(props.manifest.platform) },
  { label: t('manifest.runtime'), value: textOf(runtime.value) },
  { label: t('manifest.homepage'), value: textOf(props.manifest.homepage) },
]);

function textOf(value: unknown): string {
  return typeof value === 'string' && value ? revealInvisible(value) : EMPTY_VALUE;
}
</script>

<template>
  <div class="manifest-panel">
    <ElDescriptions :column="2" border label-width="120px">
      <ElDescriptionsItem :label="t('manifest.summary')" :span="2">
        {{ textOf(manifest.summary) }}
      </ElDescriptionsItem>
      <ElDescriptionsItem v-for="fact in facts" :key="fact.label" :label="fact.label">
        <span class="mono">{{ fact.value }}</span>
      </ElDescriptionsItem>
    </ElDescriptions>
    <CodeView class="manifest-panel__source" :text="source" />
  </div>
</template>

<style scoped lang="scss">
.manifest-panel__source {
  max-height: 420px;
  margin-top: 12px;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 6px;
}
</style>
