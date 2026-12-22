<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import OutletRow from '../../canvas/OutletRow.vue';
import { outletLabelKey } from '../../controls/labels';
import { HANDLE_TIMEOUT, handlesOf } from '../../dsl/nodeIo';
import type { NodeCardProps } from '../spec';

/**
 * 人工输入的画布卡片正文（admin-agent-v1.md 第 4.4 节）：标题，下面按出口的顺序每个按钮一行，最后一行「超时」，
 * 每行是一个 OutletRow（出口和「+」在行的右侧）。按钮还没起名时显示它的 id。
 */
defineOptions({ name: 'HumanInputCard' });

const props = defineProps<NodeCardProps<'human_input'>>();

interface Row {
  id: string;
  label: string;
}

const { t } = useI18n();
const title = computed(() => props.node.config?.title ?? '');

const rows = computed<Row[]>(() => {
  const config = props.node.config ?? { title: '', content: '', timeout_minutes: 0 };
  const actions = config.actions ?? [];
  // 出口是各按钮的 id 加最后的 timeout：下标对得上按钮的是按钮
  return handlesOf('human_input', config).map((id, index) => {
    const action = actions[index];
    const label = action ? action.label || action.id : t(outletLabelKey(HANDLE_TIMEOUT));
    return { id, label };
  });
});
</script>

<template>
  <div class="human-input-card">
    <p v-if="title" class="human-input-card__title" :title="title">{{ title }}</p>
    <OutletRow v-for="(row, index) in rows" :key="`${index}:${row.id}`" :outlet-id="row.id">
      <span class="human-input-card__label" :title="row.label">{{ row.label }}</span>
    </OutletRow>
  </div>
</template>

<style scoped lang="scss">
.human-input-card {
  display: flex;
  flex-direction: column;
  font-size: 12px;
  line-height: 20px;

  &__title {
    margin: 0 0 2px;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--el-text-color-regular);
    white-space: nowrap;
  }

  &__label {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }
}
</style>
