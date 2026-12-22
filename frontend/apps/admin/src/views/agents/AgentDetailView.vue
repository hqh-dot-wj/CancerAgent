<script setup lang="ts">
import { ProblemDetailError } from '@agent-platform/api-client';
import { ElButton, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { type AgentOut, getAgent } from '@/api/agents';
import { showProblem } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideTargetCatalog } from '@/components/model/useTargetCatalog';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { ROUTE_NAMES } from '@/router/routes';
import AgentWorkspace from './detail/AgentWorkspace.vue';

const HTTP_NOT_FOUND = 404;

/**
 * 智能体详情（/agents/:agentId?tab=…）：拉智能体，拉到以后交给 AgentWorkspace（页头、读数、页签、编辑器），
 * 按 id 加 :key，换智能体时整个重新挂载。不存在或无权查看时接口 404，整页换成「智能体不存在或无权访问」。
 * 页签、页头改了智能体（emit changed）时重新拉；删除成功后回列表。
 * 模型目录在页面级提供一份，只列有「使用」授权的模型和路由（只要登录），编排页签里的模型下拉共用，
 * 换智能体时不重拉。
 * 路由带 meta.fullHeight：主区没有内边距和滚动，这里自己管内边距，页签内容各自滚动。
 */
defineOptions({ name: 'AgentDetailView' });

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
provideTargetCatalog();

const agent = shallowRef<AgentOut>();
const notFound = ref(false);
const load = useLatestLoad({ onError: onLoadError });
const agentId = computed(() => String(route.params.agentId ?? ''));

function isNotFound(error: unknown): boolean {
  return error instanceof ProblemDetailError && error.problem.status === HTTP_NOT_FOUND;
}

/** 404（删掉了、权限被收回）整页换成「不存在」；已显示着的智能体再拉失败时只提示 */
function onLoadError(error: unknown): void {
  if (isNotFound(error)) {
    agent.value = undefined;
    notFound.value = true;
  } else if (agent.value) {
    showProblem(error);
  }
}

function reload(): Promise<void> {
  const id = agentId.value;
  return load.run(
    (signal) => getAgent(id, signal),
    (next) => {
      agent.value = next;
      notFound.value = false;
    },
  );
}

function backToList(): void {
  void router.push({ name: ROUTE_NAMES.agentList });
}

// 离开详情页时 agentId 会变成空串，那时不再拉
watch(
  agentId,
  () => {
    if (route.name !== ROUTE_NAMES.agentDetail) {
      return;
    }
    agent.value = undefined;
    notFound.value = false;
    void reload();
  },
  { immediate: true },
);
</script>

<template>
  <div v-loading="!agent && load.loading" class="agent-detail">
    <AgentWorkspace
      v-if="agent"
      :key="agent.id"
      :agent="agent"
      @changed="reload"
      @deleted="backToList"
    />
    <template v-else-if="notFound || load.failed">
      <PageHeader :title="t('menus.agents')" />
      <EmptyState v-if="notFound" :text="t('agents.notFound')" />
      <EmptyState v-else :text="t('common.loadFailed')">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
    </template>
  </div>
</template>

<style scoped lang="scss">
.agent-detail {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 20px 24px;
}
</style>
