<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { useFieldIssue } from '../../editor/issues';
import {
  HUMAN_INPUT_ACTION_LABEL_MAX_LENGTH,
  HUMAN_INPUT_ACTION_STYLES,
  type HumanInputAction,
} from './humanInput';

/**
 * 人工输入的一个按钮（HumanInputActions 用）：名称、样式、删除。问题按 /config/actions/<下标>/label、style 对上；
 * 按钮的 id（出口名）不显示，它的问题（保留名、重复，只在手写的图里出现）显示在名称下。
 * index 挂载后不再变：下标变了由外面换 key 重新挂载。
 */
defineOptions({ name: 'HumanInputActionRow' });

const props = defineProps<{
  nodeId: string;
  index: number;
  action: HumanInputAction;
  removable: boolean;
}>();

const emit = defineEmits<{
  change: [key: 'label' | 'style', value: string];
  remove: [];
}>();

const { t } = useI18n();
const idIssue = useFieldIssue(props.nodeId, pointer('id'));
const idError = computed(() => idIssue.value?.message ?? '');

function pointer(key: keyof HumanInputAction): string {
  return `/config/actions/${props.index}/${key}`;
}
</script>

<template>
  <div class="human-input-action">
    <IssueFormItem :node-id="nodeId" :path="pointer('label')" :local-error="idError">
      <ElInput
        :model-value="action.label"
        :maxlength="HUMAN_INPUT_ACTION_LABEL_MAX_LENGTH"
        :placeholder="t('agentNodes.humanInput.actionLabel')"
        :aria-label="t('agentNodes.humanInput.actionLabel')"
        @update:model-value="emit('change', 'label', $event)"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="pointer('style')">
      <ElSelect
        :model-value="action.style"
        :aria-label="t('agentNodes.humanInput.actionStyle')"
        @update:model-value="emit('change', 'style', $event)"
      >
        <ElOption
          v-for="style in HUMAN_INPUT_ACTION_STYLES"
          :key="style"
          :value="style"
          :label="t(`agentNodes.humanInput.styles.${style}`)"
        />
      </ElSelect>
    </IssueFormItem>
    <!-- 能删时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton
      class="human-input-action__remove"
      :icon="Delete"
      text
      :disabled="!removable || undefined"
      :aria-label="t('agentNodes.humanInput.removeAction')"
      :title="t('agentNodes.humanInput.removeAction')"
      @click="emit('remove')"
    />
  </div>
</template>

<style scoped lang="scss">
.human-input-action {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 112px 32px;
  gap: 0 8px;
  align-items: start;

  &__remove {
    margin-top: 4px;
  }
}
</style>
