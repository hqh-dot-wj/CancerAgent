<script setup lang="ts">
import { vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getFileDiff } from '@/api/packages';
import { isNotFound } from '@/api/problem';
import type { Changes, FileChange, FileDiff, VersionRef } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { formatBytes } from '@/utils/format';
import { revealInvisible } from '@/utils/invisible';
import DiffView from './DiffView.vue';
import { onlyLineEndings } from './lines';

/** 和上一个已发布版本比：左边是增删改的文件，右边是选中文件的逐行差异（store-v1.md 4.7） */
const props = defineProps<{
  version: VersionRef;
  changes: Changes;
  path: string;
}>();

const emit = defineEmits<{
  select: [path: string];
  /** changes 已经旧了，要重新取 */
  outdated: [];
}>();

const TONES: Readonly<Record<FileChange['change'], StatusTone>> = {
  added: 'success',
  modified: 'primary',
  removed: 'danger',
};
/** 超过 1 MiB 的文件后端不逐行比，和改动的行太多一样只说 too_large */
const COMPARE_MAX_BYTES = 1_048_576;

const { t } = useI18n();
const diff = shallowRef<FileDiff>();
const load = useLatestLoad();
const current = computed(
  () => props.changes.files.find((file) => file.path === props.path) ?? props.changes.files[0],
);
/** 两边较大的那个，都是空的就是 0 */
const size = computed(() =>
  Math.max(current.value?.before_size ?? 0, current.value?.after_size ?? 0),
);
/** 没有逐行显示的，说明原因 */
const notice = computed(() => {
  if (current.value?.is_text === false) {
    return t('diff.binary');
  }
  if (!diff.value) {
    return '';
  }
  if (diff.value.too_large) {
    return t(size.value > COMPARE_MAX_BYTES ? 'diff.tooLarge' : 'diff.tooManyChanges');
  }
  if (diff.value.lines.length === 0) {
    return t(size.value === 0 ? 'diff.emptyFile' : 'diff.sameText');
  }
  return onlyLineEndings(diff.value.lines) ? t('diff.lineEndings') : '';
});
/**
 * 列表和逐行差异各自现算和哪个版本比，中间又发布、撤回了版本就对不上；
 * 新的那个版本里也没有这个文件时，差异是 404
 */
const outdated = computed(() =>
  diff.value ? diff.value.base_version !== props.changes.base_version : isNotFound(load.error),
);

function sizes(file: FileChange): string {
  return [file.before_size, file.after_size]
    .filter((size) => size !== null)
    .map(formatBytes)
    .join(' → ');
}

/** 二进制的没法逐行比，也走一遍 run：上一个文件的差异晚回来时会被丢掉 */
function read(): Promise<void> {
  const file = current.value;
  diff.value = undefined;
  return load.run(
    async () => (file?.is_text ? getFileDiff(props.version, file.path) : undefined),
    (found) => (diff.value = found),
  );
}

watch([() => current.value?.path, () => props.changes.base_version], read, { immediate: true });
watch(outdated, (value) => value && emit('outdated'));
</script>

<template>
  <EmptyState v-if="!current" :text="t('diff.noFiles', { version: changes.base_version })" />
  <div v-else class="file-diffs">
    <ul class="file-diffs__files">
      <li v-for="file in changes.files" :key="file.path">
        <button
          type="button"
          class="file-diffs__item"
          :class="{ 'is-current': file.path === current.path }"
          :aria-current="file.path === current.path"
          @click="emit('select', file.path)"
        >
          <StatusTag :tone="TONES[file.change]" :label="t(`diff.change.${file.change}`)" />
          <span class="mono">{{ revealInvisible(file.path) }}</span>
        </button>
      </li>
    </ul>
    <section class="file-diffs__file" :aria-label="current.path">
      <header class="file-diffs__head">
        <span class="mono">{{ revealInvisible(current.path) }}</span>
        <span class="file-diffs__size">{{ sizes(current) }}</span>
        <span class="file-diffs__base">
          {{ t('diff.comparedWith', { version: changes.base_version }) }}
        </span>
      </header>
      <div v-loading="load.loading" class="file-diffs__content">
        <LoadFailure v-if="load.error" :error="load.error" @retry="read" />
        <EmptyState v-else-if="notice" :text="notice" />
        <DiffView v-else-if="diff" class="file-diffs__lines" :lines="diff.lines" />
      </div>
    </section>
  </div>
</template>

<style scoped lang="scss">
.file-diffs {
  display: flex;
  height: max(520px, calc(100vh - 320px));
  overflow: hidden;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 6px;

  &__files {
    flex: none;
    width: 260px;
    padding: 8px 0;
    margin: 0;
    overflow: auto;
    list-style: none;
    border-right: 1px solid var(--ap-border-color);
  }

  &__item {
    display: flex;
    gap: 8px;
    align-items: baseline;
    width: 100%;
    padding: 5px 12px;
    font: inherit;
    line-height: 20px;
    color: var(--ap-text-primary);
    text-align: left;
    cursor: pointer;
    background: none;
    border: none;

    &:hover {
      background: var(--ap-bg-muted);
    }

    &:focus-visible {
      outline: 2px solid var(--el-color-primary);
      outline-offset: -2px;
    }

    &.is-current {
      background: var(--el-color-primary-light-9);
    }
  }

  &__file {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-width: 0;
  }

  &__head {
    display: flex;
    flex: none;
    gap: 12px;
    align-items: baseline;
    padding: 8px 16px;
    border-bottom: 1px solid var(--ap-border-color);
  }

  &__size,
  &__base {
    flex: none;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__base {
    margin-left: auto;
  }

  &__content {
    flex: 1;
    min-height: 0;
  }

  &__lines {
    height: 100%;
  }
}
</style>
