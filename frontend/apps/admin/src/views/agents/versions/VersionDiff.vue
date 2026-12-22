<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import { outletLabelKey, useNodeNames } from '@/workflow/controls/labels';
import { findNode } from '@/workflow/dsl/graph';
import { HANDLE_OUT } from '@/workflow/dsl/nodeIo';
import type { AnyNode, Edge, Graph } from '@/workflow/dsl/types';
import { nodeRegistry } from '@/workflow/nodes/registry';
import DiffFields from './DiffFields.vue';
import DiffItem from './DiffItem.vue';
import { type ChangeKind, diffGraphs, edgeKey, isEmptyDiff } from './graphDiff';

/**
 * 版本对比的改动列表（admin-agent-v1.md 第 6 节）：先按节点分组（新增、修改的按新图里的先后，删除的在后），
 * 再是连线、会话变量、运行上限三组。节点名用新的一侧的 title，没有时用类型名；删除的节点只有旧的一侧，
 * 用旧的。两张图除了布局一样时只写「暂无改动」。
 */
defineOptions({ name: 'VersionDiff' });

const props = defineProps<{
  /** 旧的一侧：历史版本 */
  before: Graph;
  /** 新的一侧：当前草稿 */
  after: Graph;
}>();

const { t, te } = useI18n();
const names = useNodeNames();
const diff = computed(() => diffGraphs(props.before, props.after));
const empty = computed(() => isEmptyDiff(diff.value));

/** 新的一侧有这个节点就用它，没有时用旧的一侧的 */
function nodeOf(id: string): AnyNode | undefined {
  return findNode(props.after, id) ?? findNode(props.before, id);
}

function nameOf(id: string): string {
  const node = nodeOf(id);
  return node ? names.nodeName(node) : id;
}

/** 登记项按配置给的出口名（类别名等）；没登记的类型、没给名字的出口为 undefined */
function configuredOutletLabel(node: AnyNode | undefined, handle: string): string | undefined {
  if (!node?.config) {
    return undefined;
  }
  const outlets = nodeRegistry.get(node.type)?.outlets(node.config) ?? [];
  return outlets.find((item) => item.id === handle)?.label;
}

/** 出口名：配置里带的名字，没有时用 agentNodes.outlets.<id>，再没有时写出口 id */
function outletName(node: AnyNode | undefined, handle: string): string {
  const label = configuredOutletLabel(node, handle);
  if (label) {
    return label;
  }
  const key = outletLabelKey(handle);
  return te(key) ? t(key) : handle;
}

function edgeText(edge: Edge): string {
  const source = nameOf(edge.source);
  const target = nameOf(edge.target);
  if (edge.source_handle === HANDLE_OUT) {
    return t('agentVersions.diff.edge', { source, target });
  }
  const outlet = outletName(nodeOf(edge.source), edge.source_handle);
  return t('agentVersions.diff.edgeFrom', { source, outlet, target });
}

const nodes = computed(() =>
  diff.value.nodes.map((change) => ({ ...change, name: nameOf(change.key) })),
);

const edges = computed(() => {
  const listed: [ChangeKind, readonly Edge[]][] = [
    ['added', diff.value.addedEdges],
    ['removed', diff.value.removedEdges],
  ];
  return listed.flatMap(([kind, list]) =>
    list.map((edge) => ({ key: `${kind}:${edgeKey(edge)}`, kind, text: edgeText(edge) })),
  );
});
</script>

<template>
  <EmptyState v-if="empty" :text="t('agentVersions.diff.empty')" />
  <div v-else class="version-diff">
    <section v-for="node in nodes" :key="node.key" class="version-diff__group">
      <DiffItem :kind="node.kind" :name="node.name" :node-id="node.key" :fields="node.fields" />
    </section>
    <section v-if="edges.length > 0" class="version-diff__group">
      <h3 class="version-diff__title">{{ t('agentVersions.diff.groups.edges') }}</h3>
      <DiffItem v-for="edge in edges" :key="edge.key" :kind="edge.kind" :name="edge.text" />
    </section>
    <section v-if="diff.conversationVariables.length > 0" class="version-diff__group">
      <h3 class="version-diff__title">
        {{ t('agentVersions.diff.groups.conversationVariables') }}
      </h3>
      <DiffItem
        v-for="variable in diff.conversationVariables"
        :key="variable.key"
        :kind="variable.kind"
        :name="variable.key || EMPTY_VALUE"
        :fields="variable.fields"
      />
    </section>
    <section v-if="diff.limits.length > 0" class="version-diff__group">
      <h3 class="version-diff__title">{{ t('agentVersions.diff.groups.limits') }}</h3>
      <DiffFields :fields="diff.limits" />
    </section>
  </div>
</template>

<style scoped lang="scss">
.version-diff {
  display: grid;
  gap: 12px;

  &__group {
    display: grid;
    gap: 10px;
    padding: 12px 16px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 6px;
  }

  &__title {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
    line-height: 1.5;
    color: var(--ap-text-primary);
  }
}
</style>
