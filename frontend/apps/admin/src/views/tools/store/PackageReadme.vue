<script setup lang="ts">
import { MarkdownContent } from '@agent-platform/chat-ui';
import { ElButton, vLoading } from 'element-plus';
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getStoreReadme } from '@/api/store';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { toolProblemText } from '../problems';

/**
 * 一个版本的 README（store-v1.md 7.7、12.1）。包是别人写的，按不可信内容渲染：原始 HTML 当文本，
 * 不加载图片，链接在新窗口打开（MarkdownContent 的 document）。
 */
defineOptions({ name: 'PackageReadme' });

const props = defineProps<{
  packageId: string;
  version: string;
  /** 这个版本有 README */
  available: boolean;
}>();

const { t } = useI18n();
const text = ref('');
const load = useLatestLoad();

function reload(): Promise<void> {
  text.value = '';
  const { packageId, version, available } = props;
  if (!available) {
    return Promise.resolve();
  }
  return load.run(
    (signal) => getStoreReadme(packageId, version, signal),
    (readme) => {
      text.value = readme.text;
    },
  );
}

watch(
  () => [props.packageId, props.version, props.available],
  () => void reload(),
  { immediate: true },
);
</script>

<template>
  <div v-loading="load.loading" class="package-readme">
    <EmptyState v-if="load.failed" :text="toolProblemText(load.error)">
      <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
    </EmptyState>
    <EmptyState
      v-else-if="!load.loading && text.trim() === ''"
      :text="t('toolStore.detail.noReadme')"
    />
    <MarkdownContent v-else class="package-readme__content" :text="text" variant="document" />
  </div>
</template>

<style scoped lang="scss">
.package-readme {
  min-height: 160px;

  &__content {
    font-size: 14px;
    line-height: 1.7;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;

    :deep(p),
    :deep(ul),
    :deep(ol),
    :deep(pre),
    :deep(blockquote),
    :deep(table) {
      margin: 0 0 12px;
    }

    :deep(h1),
    :deep(h2),
    :deep(h3),
    :deep(h4) {
      margin: 24px 0 8px;
      font-weight: 600;
      line-height: 1.4;
    }

    :deep(h1) {
      font-size: 20px;
    }

    :deep(h2) {
      font-size: 17px;
    }

    :deep(h3),
    :deep(h4) {
      font-size: 15px;
    }

    :deep(> :first-child) {
      margin-top: 0;
    }

    :deep(> :last-child) {
      margin-bottom: 0;
    }

    :deep(ul),
    :deep(ol) {
      padding-left: 24px;
    }

    // 全局重置去掉了列表符号
    :deep(ul) {
      list-style: disc;
    }

    :deep(ol) {
      list-style: decimal;
    }

    :deep(a) {
      color: var(--el-color-primary);
    }

    :deep(pre) {
      padding: 10px 12px;
      overflow: auto;
      font-size: 13px;
      background: var(--ap-bg-surface);
      border: 1px solid var(--ap-border-color);
      border-radius: 6px;
    }

    :deep(code) {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }

    :deep(blockquote) {
      padding-left: 12px;
      color: var(--ap-text-secondary);
      border-left: 3px solid var(--ap-border-color);
    }

    :deep(table) {
      border-collapse: collapse;
    }

    :deep(th),
    :deep(td) {
      padding: 6px 10px;
      text-align: start;
      border: 1px solid var(--ap-border-color);
    }
  }
}
</style>
