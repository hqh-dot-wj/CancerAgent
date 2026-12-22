<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton, useFormDisabled, vLoading } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { deleteToolBinding, type ToolBindingOut } from '@/api/toolBindings';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import { type BindingListRow, bindingRows, TOOL_BINDING_IDS_MAX } from './bindingForm';
import BindingDialog from './BindingDialog.vue';
import BindingRow from './BindingRow.vue';
import { useAgentTools } from './useAgentTools';

/**
 * 智能体的工具绑定（admin-agent-v1.md 第 4.4 节「工具绑定」）：列出这个智能体的全部绑定，勾上的进
 * tool_binding_ids（最多 10 个，满了以后没勾的不能再勾）。有 edit 时能添加、编辑、删除；删除时线上版本还在用
 * 返回 409 TOOL_BINDING_IN_USE，按错误码文案提示。
 * - 勾上的行包在 IssueFormItem 里，问题按 /config/tool_binding_ids/<在列表里的下标> 对上（下标变了换 key 重新挂载）；
 *   列表本身的问题（函数太多、还不能用）显示在「添加工具」下；
 * - tool_binding_ids 里有、列表里没有的（已删除）和重复的也各列一行，只能取消勾选（取消的是这一个下标）。
 * 只读跟着所在 ElForm 的 disabled。
 */
defineOptions({ name: 'BindingList' });

const props = defineProps<{
  nodeId: string;
  selected: readonly string[];
}>();

const emit = defineEmits<{ 'update:selected': [ids: string[]] }>();

const { t } = useI18n();
const tools = useAgentTools();
tools?.bindings.ensure();
const formDisabled = useFormDisabled();
const dialogOpen = ref(false);
const editing = ref<ToolBindingOut | null>(null);

const editable = computed(() => tools?.canEdit.value ?? false);
const loading = computed(() => tools?.bindings.load.loading ?? false);
/** 拉回来过：没拉成时不说「暂无」（错误已经提示过） */
const ready = computed(() => tools?.bindings.ready.value ?? false);
const full = computed(() => props.selected.length >= TOOL_BINDING_IDS_MAX);

const rows = computed(() =>
  bindingRows(tools?.bindings.items.value ?? [], props.selected, ready.value),
);

/** 勾上加到末尾；取消只去掉这一行的下标（重复的各自取消） */
function toggle(row: BindingListRow, checked: boolean): void {
  emit(
    'update:selected',
    checked ? [...props.selected, row.id] : props.selected.filter((_, at) => at !== row.position),
  );
}

function openDialog(binding: ToolBindingOut | null): void {
  editing.value = binding;
  dialogOpen.value = true;
}

async function remove(binding: ToolBindingOut): Promise<void> {
  if (!tools) {
    return;
  }
  await deleteToolBinding(tools.agentId, binding.id);
  tools.bindings.drop(binding.id);
  if (props.selected.includes(binding.id)) {
    emit(
      'update:selected',
      props.selected.filter((id) => id !== binding.id),
    );
  }
}

function saved(binding: ToolBindingOut): void {
  tools?.bindings.put(binding);
}
</script>

<template>
  <div v-if="tools" v-loading="loading" class="binding-list">
    <template v-for="row in rows" :key="`${row.id}:${row.position}`">
      <IssueFormItem
        v-if="row.position >= 0"
        class="binding-list__item"
        :node-id="nodeId"
        :path="`/config/tool_binding_ids/${row.position}`"
      >
        <BindingRow
          :id="row.id"
          :binding="row.binding"
          :checked="true"
          :editable="editable"
          :disabled="formDisabled"
          @toggle="toggle(row, $event)"
          @edit="openDialog"
          @remove="remove"
        />
      </IssueFormItem>
      <div v-else class="binding-list__item">
        <BindingRow
          :id="row.id"
          :binding="row.binding"
          :checked="false"
          :full="full"
          :editable="editable"
          :disabled="formDisabled"
          @toggle="toggle(row, $event)"
          @edit="openDialog"
          @remove="remove"
        />
      </div>
    </template>
    <p v-if="rows.length === 0 && ready" class="binding-list__empty">
      {{ t('agentTools.bindings.empty') }}
    </p>
    <IssueFormItem class="binding-list__add" :node-id="nodeId" path="/config/tool_binding_ids">
      <ElButton v-if="editable" :icon="Plus" @click="openDialog(null)">
        {{ t('agentTools.bindings.add') }}
      </ElButton>
    </IssueFormItem>
    <BindingDialog
      v-if="editable"
      v-model="dialogOpen"
      :agent-id="tools.agentId"
      :binding="editing"
      @saved="saved"
    />
  </div>
</template>

<style scoped lang="scss">
.binding-list {
  width: 100%;

  &__item {
    margin-bottom: 4px;

    // 问题跟在行下占一行，不浮在下一行上
    :deep(.el-form-item__error) {
      position: static;
    }
  }

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }

  &__add {
    margin-bottom: 0;
  }
}
</style>
