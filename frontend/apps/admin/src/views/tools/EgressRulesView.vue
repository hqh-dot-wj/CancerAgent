<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElButton, ElMessage, ElSwitch, ElTableColumn } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  deleteEgressRule,
  type EgressRuleOut,
  listEgressRules,
  updateEgressRule,
} from '@/api/tools';
import { confirmThenRun } from '@/components/common/confirm';
import PageHeader from '@/components/common/PageHeader.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import HubTable from '@/views/models/shared/HubTable.vue';
import EgressRuleDialog from './egress/EgressRuleDialog.vue';
import { showToolProblem } from './problems';

/**
 * 出网白名单（/tools/egress，要 tool.read；toolhub-v1.md 12.5）：HTTP 请求节点能访问的地址。
 * 全部规则一次取完（最多 500 条）。有 tool.manage 时能新建、编辑、删除和直接切「启用」，否则只读。
 */
defineOptions({ name: 'EgressRulesView' });

const { t } = useI18n();
const { has } = useCan();
const manageable = computed(() => has('tool.manage'));
const rules = shallowRef<EgressRuleOut[]>([]);
const load = useLatestLoad({ onError: showToolProblem });
const editing = ref<EgressRuleOut>();
const dialogOpen = ref(false);
/** 正在切换启用的规则 */
const toggling = reactive(new Set<string>());

function reload(): Promise<void> {
  return load.run(
    (signal) => listEgressRules(signal),
    (next) => (rules.value = next),
  );
}

function open(rule?: EgressRuleOut): void {
  editing.value = rule;
  dialogOpen.value = true;
}

async function setEnabled(rule: EgressRuleOut, enabled: boolean): Promise<void> {
  toggling.add(rule.id);
  try {
    const saved = await updateEgressRule(rule, { enabled });
    rules.value = rules.value.map((item) => (item.id === saved.id ? saved : item));
    ElMessage.success(t('tools.egress.toast.saved'));
  } catch (error) {
    showToolProblem(error);
  } finally {
    toggling.delete(rule.id);
  }
}

function remove(rule: EgressRuleOut): Promise<void> {
  const options = {
    title: t('tools.egress.deleteTitle'),
    message: t('tools.egress.deleteConfirm'),
    confirmText: t('tools.egress.delete'),
    danger: true,
  };
  return confirmThenRun(
    options,
    async () => {
      await deleteEgressRule(rule.id);
      ElMessage.success(t('tools.egress.toast.deleted'));
      await reload();
    },
    showToolProblem,
  );
}

void reload();
</script>

<template>
  <div class="egress-rules">
    <PageHeader :title="t('menus.egressRules')">
      <template #actions>
        <Can perm="tool.manage">
          <ElButton type="primary" @click="open()">{{ t('tools.egress.create') }}</ElButton>
        </Can>
      </template>
    </PageHeader>
    <HubTable
      :rows="rules"
      :loading="load.loading"
      :failed="load.failed"
      :empty-text="t('tools.egress.empty')"
      row-key="id"
      @retry="reload"
    >
      <ElTableColumn prop="scheme" :label="t('tools.egress.columns.scheme')" width="90" />
      <!-- @vue-generic {EgressRuleOut} -->
      <ElTableColumn :label="t('tools.egress.columns.host')" min-width="220">
        <template #default="{ row }">
          <code class="egress-rules__mono">{{ row.host }}</code>
        </template>
      </ElTableColumn>
      <ElTableColumn prop="port" :label="t('tools.egress.columns.port')" width="90" />
      <!-- @vue-generic {EgressRuleOut} -->
      <ElTableColumn :label="t('tools.egress.columns.pathPrefix')" min-width="160">
        <template #default="{ row }">
          <code class="egress-rules__mono">{{ row.path_prefix }}</code>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {EgressRuleOut} -->
      <ElTableColumn :label="t('tools.egress.columns.note')" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ row.note || EMPTY_VALUE }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EgressRuleOut} -->
      <ElTableColumn :label="t('tools.egress.columns.enabled')" width="90">
        <template #default="{ row }">
          <ElSwitch
            v-if="row.id"
            :model-value="row.enabled"
            :disabled="!manageable || toggling.has(row.id)"
            :aria-label="t('tools.egress.columns.enabled')"
            @update:model-value="setEnabled(row, Boolean($event))"
          />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {EgressRuleOut} -->
      <ElTableColumn v-if="manageable" :label="t('tools.egress.columns.actions')" width="130">
        <template #default="{ row }">
          <template v-if="row.id">
            <ElButton link type="primary" @click="open(row)">{{ t('tools.egress.edit') }}</ElButton>
            <ElButton link type="danger" @click="remove(row)">{{
              t('tools.egress.delete')
            }}</ElButton>
          </template>
        </template>
      </ElTableColumn>
      <template v-if="manageable" #empty>
        <ElButton type="primary" @click="open()">{{ t('tools.egress.create') }}</ElButton>
      </template>
    </HubTable>
    <EgressRuleDialog v-if="manageable" v-model="dialogOpen" :rule="editing" @saved="reload" />
  </div>
</template>

<style scoped lang="scss">
.egress-rules {
  &__mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
}
</style>
