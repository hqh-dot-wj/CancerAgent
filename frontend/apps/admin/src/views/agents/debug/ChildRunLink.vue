<script setup lang="ts">
import { ElButton } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import RunDetailDrawer from './RunDetailDrawer.vue';

/**
 * 「子运行」（agent-v1.md 第 28.5 节）：子流程节点、智能体工具调起的子运行。点开时在当前抽屉上再叠一层运行详情
 * （RunDetailDrawer，GET /runs/{run_id}），子运行的步骤在那一层看，不并进父运行的步骤表；子运行里还有子运行时
 * 照样往上叠。抽屉第一次点开时才挂载。
 */
defineOptions({ name: 'ChildRunLink' });

defineProps<{ runId: string }>();

const { t } = useI18n();
const open = ref(false);
const opened = ref(false);

function show(): void {
  opened.value = true;
  open.value = true;
}
</script>

<template>
  <span class="child-run-link">
    <ElButton link type="primary" @click="show">{{ t('agentRuns.steps.childRun') }}</ElButton>
    <RunDetailDrawer v-if="opened" v-model="open" :run-id="runId" :graph="null" nested />
  </span>
</template>
