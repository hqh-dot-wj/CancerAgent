<script setup lang="ts">
import { Close, CopyDocument } from '@element-plus/icons-vue';
import { ElButton, ElIcon, ElInput, ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { copyText } from '@/utils/clipboard';
import { useNodeNames } from '../controls/labels';
import type { AnyNode } from '../dsl/types';
import type { AnyNodeSpec } from '../nodes/spec';
import type { NodeMenuAction } from './menuActions';

/**
 * 配置面板头（admin-agent-v1.md 第 4.4 节）：图标、可编辑的 title（最多 50 字，空着时显示类型名）、关闭；
 * 下面一行是节点 id（灰色小字，可复制，模板里引用的就是它）和「试跑」「从这里运行」。
 */
defineOptions({ name: 'InspectorHeader' });

const props = defineProps<{
  node: AnyNode;
  spec: AnyNodeSpec | undefined;
  readonly: boolean;
  /** 试跑、从这里运行里能点的 */
  actions: readonly NodeMenuAction[];
}>();

const emit = defineEmits<{
  rename: [title: string];
  action: [action: NodeMenuAction];
  close: [];
}>();

const TITLE_MAX_LENGTH = 50;

const { t } = useI18n();
const { typeName } = useNodeNames();

async function copyId(): Promise<void> {
  if (await copyText(props.node.id)) {
    ElMessage.success(t('common.copied'));
  } else {
    ElMessage.error(t('common.copyFailed'));
  }
}
</script>

<template>
  <header class="inspector-header">
    <div class="inspector-header__row">
      <ElIcon v-if="spec" class="inspector-header__icon"><component :is="spec.icon" /></ElIcon>
      <ElInput
        class="inspector-header__title"
        :model-value="node.title ?? ''"
        :maxlength="TITLE_MAX_LENGTH"
        :placeholder="typeName(node.type)"
        :disabled="readonly || !spec"
        :aria-label="t('agentCanvas.inspector.title')"
        @update:model-value="emit('rename', $event)"
      />
      <ElButton :icon="Close" text circle :aria-label="t('common.close')" @click="emit('close')" />
    </div>
    <div class="inspector-header__meta">
      <span class="inspector-header__id">{{ node.id }}</span>
      <ElButton
        :icon="CopyDocument"
        link
        size="small"
        :aria-label="t('common.copy')"
        @click="copyId"
      />
      <span v-if="actions.length > 0" class="inspector-header__actions">
        <ElButton
          v-for="action in actions"
          :key="action"
          size="small"
          :data-action="action"
          @click="emit('action', action)"
        >
          {{ t(`agentCanvas.node.menu.${action}`) }}
        </ElButton>
      </span>
    </div>
  </header>
</template>

<style scoped lang="scss">
.inspector-header {
  flex: none;
  padding: 12px 16px 8px;
  border-bottom: 1px solid var(--ap-border-color);

  &__row {
    display: flex;
    gap: 8px;
    align-items: center;
  }

  &__icon {
    flex: none;
    font-size: 20px;
    color: var(--el-color-primary);
  }

  &__title {
    flex: 1;
    min-width: 0;
  }

  &__meta {
    display: flex;
    gap: 4px;
    align-items: center;
    min-height: 28px;
    margin-top: 4px;
  }

  &__id {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-family: var(--el-font-family-mono, monospace);
    font-size: 12px;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }

  &__actions {
    display: flex;
    gap: 8px;
    margin-left: auto;

    .el-button + .el-button {
      margin-left: 0;
    }
  }
}
</style>
