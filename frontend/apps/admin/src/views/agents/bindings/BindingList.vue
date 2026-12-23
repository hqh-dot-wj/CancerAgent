<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton, useFormDisabled, vLoading } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { deleteToolBinding, type ToolBindingOut } from '@/api/toolBindings';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import BindingDialog from './BindingDialog.vue';
import type { BindingListRow } from './bindingForm';
import { BINDING_KINDS, type BindingKind, isOfKind, KIND_TEXTS, kindRows } from './bindingKinds';
import BindingRow from './BindingRow.vue';
import { useAgentTools } from './useAgentTools';

/**
 * 智能体的绑定（admin-agent-v1.md 第 4.4 节「工具绑定」，store-v1.md 12.3）：智能体节点的「工具」「技能」两组
 * 各挂一个，按 kind 只列、只添加这一类，勾上的进 tool_binding_ids（最多 10 个）或 skill_binding_ids（最多 5 个），
 * 满了以后没勾的不能再勾。有 edit 时能添加、编辑、删除；删除时线上版本还在用返回 409 TOOL_BINDING_IN_USE，
 * 按错误码文案提示。
 * - 勾上的行包在 IssueFormItem 里，问题按 /config/<字段>/<在列表里的下标> 对上（下标变了换 key 重新挂载）；
 *   列表本身的问题（函数太多、还不能用）显示在「添加」下；
 * - 选中的里面列表没有的（已删除）、重复的、不是这一类的也各列一行，只能取消勾选（取消的是这一个下标）。
 * 只读跟着所在 ElForm 的 disabled。
 */
defineOptions({ name: 'BindingList' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    selected: readonly string[];
    /** 列哪一类；挂载后不再变 */
    kind?: BindingKind;
  }>(),
  { kind: 'tool' },
);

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
const spec = computed(() => BINDING_KINDS[props.kind]);
const texts = computed(() => KIND_TEXTS[props.kind]);
const full = computed(() => props.selected.length >= spec.value.max);

const rows = computed(() =>
  kindRows(tools?.bindings.items.value ?? [], props.selected, props.kind, ready.value),
);

/** 不是这一类的在另一组里编辑、删除 */
function rowEditable({ binding }: BindingListRow): boolean {
  return editable.value && binding !== null && isOfKind(binding, props.kind);
}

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
        :path="`${spec.path}/${row.position}`"
      >
        <BindingRow
          :id="row.id"
          :binding="row.binding"
          :checked="true"
          :editable="rowEditable(row)"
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
      {{ t(texts.empty) }}
    </p>
    <IssueFormItem class="binding-list__add" :node-id="nodeId" :path="spec.path">
      <ElButton v-if="editable" :icon="Plus" @click="openDialog(null)">
        {{ t(texts.add) }}
      </ElButton>
    </IssueFormItem>
    <BindingDialog
      v-if="editable"
      v-model="dialogOpen"
      :agent-id="tools.agentId"
      :binding="editing"
      :kind="kind"
      @saved="saved"
    />
  </div>
</template>

<style scoped lang="scss">
.binding-list {
  width: 100%;

  &__item {
    margin-bottom: 4px;
  }

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }

  &__add {
    margin-bottom: 0;
  }

  // 问题另起一行、占住位置，不浮在下一行或者下一组的标题上
  :deep(.el-form-item__error) {
    position: static;
    width: 100%;
  }

  // 节点面板只有三百多像素宽：标签和按钮连在一起靠右，剩下的地方放不下名字时名字换到上一行（太长就折行，不截断）。
  // 做法是从右往左排、向上换行，名字排在最后；DOM 顺序没变，Tab 仍然先到勾选框
  :deep(.binding-row) {
    flex-flow: row-reverse wrap-reverse;
    row-gap: 0;
  }

  :deep(.binding-row__actions) {
    order: 1;
  }

  :deep(.binding-row__meta) {
    order: 2;
  }

  :deep(.binding-row__check) {
    flex: 1 1 auto;
    order: 3;
    max-width: 100%;
    height: auto;
    min-height: 32px;
    white-space: normal;
  }

  :deep(.el-checkbox__label) {
    padding-block: 5px;
    line-height: 1.5;
    overflow-wrap: anywhere;
  }
}
</style>
