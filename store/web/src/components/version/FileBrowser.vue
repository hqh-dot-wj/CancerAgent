<script setup lang="ts">
import { ElButton, ElTree, type TreeNodeData, vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getFile, listFiles } from '@/api/packages';
import { showProblem } from '@/api/problem';
import type { FileContent, FileEntry, VersionRef } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { formatBytes } from '@/utils/format';
import { revealInvisible } from '@/utils/invisible';
import CodeView from './CodeView.vue';
import { buildFileTree, type FileNode, pickFile } from './fileTree';
import { numberLines } from './lines';

/** 包里的文件：左边目录树，右边纯文本内容；二进制只显示类型和大小（store-v1.md 4.7） */
const props = defineProps<{
  version: VersionRef;
  /** 打开哪个文件；空串时挑一个说明文件 */
  path: string;
  line: number;
}>();

const emit = defineEmits<{
  select: [path: string];
}>();

const TREE_PROPS = { label: 'label', children: 'children' };

const { t } = useI18n();
const files = shallowRef<FileEntry[]>([]);
const content = shallowRef<FileContent>();
const listing = useLatestLoad();
const reading = useLatestLoad();
const tree = computed(() => buildFileTree(files.value));
const current = computed(() => pickFile(files.value, props.path));
/** 要标的行在没给的那部分里（最后一行可能只截到一半，也算），0 是没有 */
const missingLine = computed(() => {
  if (!content.value?.truncated || props.line === 0) {
    return 0;
  }
  const { count } = numberLines(revealInvisible(content.value.text ?? ''));
  return props.line < count ? 0 : props.line;
});

function loadFiles(): Promise<void> {
  return listing.run(
    () => listFiles(props.version),
    (found) => (files.value = found),
  );
}

/** 二进制的不取内容，也走一遍 run：上一个文件的内容晚回来时会被丢掉 */
function read(full = false): Promise<void> {
  const file = current.value;
  return reading.run(
    async () => (file?.is_text ? getFile(props.version, file.path, full) : undefined),
    (found) => (content.value = found),
  );
}

function onNodeClick(data: TreeNodeData): void {
  const { file } = data as FileNode;
  if (file) {
    emit('select', file.path);
  }
}

watch(
  () => current.value?.path,
  () => {
    content.value = undefined;
    void read();
  },
);
watch(missingLine, (line) => line > 0 && read(true));
// 全文没取到时开头一段还留着，原因弹出来说
watch(
  () => reading.error,
  (error) => error && content.value && showProblem(error),
);
void loadFiles();
</script>

<template>
  <div v-loading="listing.loading" class="file-browser">
    <template v-if="files.length > 0">
      <ElTree
        class="file-browser__tree"
        :data="tree"
        :props="TREE_PROPS"
        node-key="key"
        :current-node-key="current?.path"
        :indent="14"
        highlight-current
        default-expand-all
        @node-click="onNodeClick"
      />
      <section class="file-browser__file" :aria-label="current?.path ?? path">
        <header class="file-browser__head">
          <span class="mono">{{ revealInvisible(current?.path ?? path) }}</span>
          <span v-if="current" class="file-browser__size">{{ formatBytes(current.size) }}</span>
          <template v-if="content?.truncated">
            <span class="file-browser__truncated">{{ t('files.truncated') }}</span>
            <ElButton
              link
              type="primary"
              size="small"
              :loading="reading.loading"
              @click="read(true)"
            >
              {{ t('files.showAll') }}
            </ElButton>
          </template>
        </header>
        <div v-loading="reading.loading" class="file-browser__content">
          <EmptyState v-if="!current" :text="t('errors.FILE_NOT_FOUND')" />
          <LoadFailure
            v-else-if="reading.error && !content"
            :error="reading.error"
            @retry="read()"
          />
          <EmptyState v-else-if="!current.is_text" :text="t('files.binary')" />
          <CodeView
            v-else-if="content"
            class="file-browser__code"
            :text="content.text ?? ''"
            :line="line"
          />
        </div>
      </section>
    </template>
    <LoadFailure v-else-if="listing.error" :error="listing.error" @retry="loadFiles" />
  </div>
</template>

<style scoped lang="scss">
.file-browser {
  display: flex;
  height: max(520px, calc(100vh - 320px));
  overflow: hidden;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 6px;

  > :only-child {
    flex: 1;
  }

  &__tree {
    flex: none;
    width: 260px;
    padding: 8px 0;
    overflow: auto;
    background: none;
    border-right: 1px solid var(--ap-border-color);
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

  &__size {
    flex: none;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__truncated {
    flex: none;
    font-size: 12px;
    color: var(--el-color-warning);
  }

  &__content {
    flex: 1;
    min-height: 0;
  }

  &__code {
    height: 100%;
  }
}
</style>
