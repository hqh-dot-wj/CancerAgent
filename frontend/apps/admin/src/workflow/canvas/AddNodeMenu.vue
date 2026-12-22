<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElDropdown, ElDropdownItem, ElDropdownMenu, ElIcon } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useNodeNames } from '../controls/labels';
import type { NodeType } from '../dsl/types';
import type { AnyNodeSpec } from '../nodes/spec';

/**
 * 出口旁的「+」（admin-agent-v1.md 第 4.4 节）：点开是节点类型菜单，按节点库的分组排，组间有分隔线；
 * 选一项 emit pick，画布把新节点接在这个出口后面。按钮带 nodrag、nopan，点它不会拖动节点或平移画布。
 */
defineOptions({ name: 'AddNodeMenu' });

const props = defineProps<{
  /** 能新建的节点类型，按节点库的分组 */
  groups: readonly (readonly AnyNodeSpec[])[];
}>();

const emit = defineEmits<{ pick: [type: NodeType] }>();

const { t } = useI18n();
const { typeName } = useNodeNames();

const items = computed(() =>
  props.groups.flatMap((specs, group) =>
    specs.map((spec, index) => ({ spec, divided: group > 0 && index === 0 })),
  ),
);

function pick(type: NodeType): void {
  emit('pick', type);
}
</script>

<template>
  <ElDropdown trigger="click" placement="right-start" @command="pick">
    <button
      type="button"
      class="add-node-menu__trigger nodrag nopan"
      :aria-label="t('agentCanvas.node.add')"
      @click.stop
    >
      <ElIcon><Plus /></ElIcon>
    </button>
    <template #dropdown>
      <ElDropdownMenu>
        <ElDropdownItem
          v-for="item in items"
          :key="item.spec.type"
          :command="item.spec.type"
          :divided="item.divided"
        >
          <ElIcon class="add-node-menu__icon"><component :is="item.spec.icon" /></ElIcon>
          {{ typeName(item.spec.type) }}
        </ElDropdownItem>
      </ElDropdownMenu>
    </template>
  </ElDropdown>
</template>

<style scoped lang="scss">
.add-node-menu__trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  padding: 0;
  font-size: 12px;
  color: #fff;
  cursor: pointer;
  background: var(--el-color-primary);
  border: none;
  border-radius: 50%;
}

.add-node-menu__icon {
  margin-right: 6px;
}
</style>
