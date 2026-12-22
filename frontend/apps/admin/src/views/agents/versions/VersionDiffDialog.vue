<script setup lang="ts">
import { ElButton, ElDialog, vLoading } from 'element-plus';
import { computed, inject, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AgentOut, type AgentVersionOut, getAgentVersion, getDraft } from '@/api/agents';
import { problemMessage } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { Graph } from '@/workflow/dsl/types';
import { DRAFT_EDITOR_KEY } from '@/workflow/editor/context';
import VersionDiff from './VersionDiff.vue';

/**
 * 历史版本和当前草稿的对比（admin-agent-v1.md 第 6 节「版本对比」），权限同「查看」：
 * 旧的一侧是这个版本（GET …/versions/{id}），新的一侧是草稿。草稿用编辑器里的图（含还没存上的修改）；
 * 编辑器还没加载完、或不在时按 GET …/draft 取。版本表的行和历史版本查看的右上角共用。
 */
defineOptions({ name: 'VersionDiffDialog' });

const props = defineProps<{
  agent: AgentOut;
  version: AgentVersionOut;
}>();

const visible = defineModel<boolean>({ required: true });

interface Loaded {
  version: Graph;
  /** 打开时编辑器里有图就不取，为 null */
  draft: Graph | null;
}

const { t } = useI18n();
const editor = inject(DRAFT_EDITOR_KEY, null);
const load = useLatestLoad();
const loaded = shallowRef<Loaded>();
const draft = computed(() => editor?.graph.value ?? loaded.value?.draft ?? null);

async function fetchGraphs(signal: AbortSignal): Promise<Loaded> {
  const agentId = props.agent.id;
  const draftTask = editor?.graph.value ? null : getDraft(agentId, signal);
  const [detail, fetched] = await Promise.all([
    getAgentVersion(agentId, props.version.id, signal),
    draftTask,
  ]);
  return { version: detail.graph, draft: fetched?.data.graph ?? null };
}

function reload(): Promise<void> {
  return load.run(fetchGraphs, (next) => {
    loaded.value = next;
  });
}

watch(
  () => [visible.value, props.version.id] as const,
  ([open]) => {
    if (open) {
      loaded.value = undefined;
      void reload();
    }
  },
  { immediate: true },
);
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('agentVersions.diff.title', { version: version.version })"
    width="880px"
    append-to-body
    destroy-on-close
  >
    <div v-loading="load.loading" class="version-diff-dialog">
      <EmptyState v-if="load.failed" :text="problemMessage(load.error)">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <VersionDiff v-else-if="loaded && draft" :before="loaded.version" :after="draft" />
    </div>
  </ElDialog>
</template>

<style scoped lang="scss">
.version-diff-dialog {
  min-height: 160px;
}
</style>
