<script setup lang="ts">
import {
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  createGroup,
  GROUP_NAME_MAX_LENGTH,
  GROUP_SORT_ORDER_LIMIT,
  type GroupOut,
  updateGroup,
} from '@/api/groups';
import { fieldProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import GroupTreeSelect from '@/components/iam/GroupTreeSelect.vue';
import { nameIssueText } from '@/components/iam/names';
import { groupCreateInput, type GroupForm, groupFormOf, groupUpdatePatch } from './groupRules';

defineOptions({ name: 'GroupFormDialog' });

/**
 * 新建 / 编辑部门：名称、上级部门（清空即顶层）、排序值。group 有值时为编辑，
 * 上级不能选它自己和它的下级；新建时 parentId 为预选的上级（空串为顶层）。
 */
const props = withDefaults(
  defineProps<{
    /** 页面维护的全部部门，给上级选择器用 */
    groups: GroupOut[];
    group?: GroupOut;
    parentId?: string;
  }>(),
  { group: undefined, parentId: '' },
);

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [group: GroupOut];
}>();

/** 重名、名称不合规（不可见字符、斜杠）显示在名称下面，其余错误用消息提示 */
const NAME_TAKEN = 'GROUP_NAME_TAKEN';

const { t } = useI18n();
const form = reactive<GroupForm>(groupFormOf());
const saving = ref(false);
const nameError = ref('');

const editing = computed(() => props.group !== undefined);
const title = computed(() =>
  t(editing.value ? 'groups.form.editTitle' : 'groups.form.createTitle'),
);
const excluded = computed(() => (props.group ? [props.group.id] : []));
const canSubmit = computed(() => form.name.trim() !== '');

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, groupFormOf(props.group, props.parentId));
      nameError.value = '';
    }
  },
  { immediate: true },
);

watch(
  () => form.name,
  () => {
    nameError.value = '';
  },
);

/** 编辑时什么都没改就不发请求 */
function save(): Promise<GroupOut> {
  if (!props.group) {
    return createGroup(groupCreateInput(form));
  }
  const patch = groupUpdatePatch(props.group, form);
  return Object.keys(patch).length > 0
    ? updateGroup(props.group.id, patch)
    : Promise.resolve(props.group);
}

/** 部门名会拼进「 / 」路径显示，另外不能含斜杠 */
function validate(): boolean {
  nameError.value = nameIssueText(form.name, { path: true });
  return nameError.value === '';
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value || !validate()) {
    return;
  }
  saving.value = true;
  try {
    const group = await save();
    ElMessage.success(t(editing.value ? 'groups.saved' : 'groups.created'));
    visible.value = false;
    emit('saved', group);
  } catch (error) {
    nameError.value = fieldProblem(error, NAME_TAKEN);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="title"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="group-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('groups.form.name')" :error="nameError" required>
        <ElInput v-model="form.name" name="name" :maxlength="GROUP_NAME_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('groups.form.parent')">
        <GroupTreeSelect
          v-model="form.parent"
          :groups="groups"
          :exclude-subtree-of="excluded"
          :placeholder="t('groups.form.topLevel')"
          :aria-label="t('groups.form.parent')"
        />
      </ElFormItem>
      <ElFormItem :label="t('groups.form.sortOrder')">
        <ElInputNumber
          :model-value="form.sortOrder"
          name="sort_order"
          :min="-GROUP_SORT_ORDER_LIMIT"
          :max="GROUP_SORT_ORDER_LIMIT"
          :precision="0"
          :value-on-clear="0"
          controls-position="right"
          @update:model-value="form.sortOrder = $event ?? 0"
        />
      </ElFormItem>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('groups.form.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.group-form {
  padding-top: 4px;

  :deep(.el-input-number) {
    width: 160px;
  }
}
</style>
