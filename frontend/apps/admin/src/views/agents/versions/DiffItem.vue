<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import DiffFields from './DiffFields.vue';
import type { ChangeKind, FieldChange } from './graphDiff';

/**
 * 版本对比里的一项（节点、连线、会话变量）：「新增」「删除」「修改」标签、名字，节点另有灰色的 id
 * （模板里引用的就是它，同名的节点靠它分开）；修改的项下面是字段行。
 */
defineOptions({ name: 'DiffItem' });

withDefaults(
  defineProps<{
    kind: ChangeKind;
    name: string;
    /** 连线、会话变量不给 */
    nodeId?: string;
    fields?: readonly FieldChange[];
  }>(),
  { nodeId: '', fields: () => [] },
);

const TONES: Readonly<Record<ChangeKind, StatusTone>> = {
  added: 'success',
  removed: 'danger',
  changed: 'warning',
};

const { t } = useI18n();
</script>

<template>
  <div class="diff-item" :data-kind="kind">
    <div class="diff-item__head">
      <StatusTag :tone="TONES[kind]" :label="t(`agentVersions.diff.kinds.${kind}`)" />
      <span class="diff-item__name">{{ name }}</span>
      <span v-if="nodeId" class="diff-item__id">{{ nodeId }}</span>
    </div>
    <DiffFields v-if="fields.length > 0" class="diff-item__fields" :fields="fields" />
  </div>
</template>

<style scoped lang="scss">
.diff-item {
  display: grid;
  gap: 8px;

  &__head {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-weight: 500;
    color: var(--ap-text-primary);
    white-space: nowrap;
  }

  &__id {
    flex: none;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
