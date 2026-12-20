<script setup lang="ts">
import { MoreFilled } from '@element-plus/icons-vue';
import { ElButton, ElDropdown, ElDropdownItem, ElDropdownMenu } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type GroupCommand, isGroupCommand } from './groupRules';

defineOptions({ name: 'GroupNodeActions' });

/**
 * 部门树节点的「更多操作」：新建子部门、编辑、删除。有下级部门或直属成员时删除置灰（状态不允许）；
 * 没有 iam.group.manage 时由调用方不渲染本组件。点击不冒泡到树节点，不会顺带切换选中。
 */
defineProps<{
  /** 没有下级部门和直属成员 */
  deletable: boolean;
}>();

const emit = defineEmits<{
  command: [command: GroupCommand];
}>();

const { t } = useI18n();
/** 菜单展开时按钮保持可见（树节点只在悬停或选中时显示它） */
const open = ref(false);

function onCommand(command: unknown): void {
  if (isGroupCommand(command)) {
    emit('command', command);
  }
}
</script>

<template>
  <span class="group-node-actions" :class="{ 'is-open': open }" @click.stop>
    <ElDropdown trigger="click" @command="onCommand" @visible-change="open = $event">
      <ElButton link :icon="MoreFilled" :aria-label="t('groups.more')" />
      <template #dropdown>
        <ElDropdownMenu>
          <ElDropdownItem command="createChild">{{ t('groups.createChild') }}</ElDropdownItem>
          <ElDropdownItem command="edit">{{ t('groups.edit') }}</ElDropdownItem>
          <ElDropdownItem
            command="delete"
            divided
            :disabled="!deletable"
            :title="deletable ? undefined : t('groups.notEmpty')"
          >
            {{ t('groups.delete') }}
          </ElDropdownItem>
        </ElDropdownMenu>
      </template>
    </ElDropdown>
  </span>
</template>

<style scoped lang="scss">
.group-node-actions {
  display: inline-flex;
  align-items: center;
}
</style>
