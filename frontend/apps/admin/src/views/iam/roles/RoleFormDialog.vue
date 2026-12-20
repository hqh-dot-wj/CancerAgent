<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { fieldProblem } from '@/api/problem';
import {
  createRole,
  ROLE_DESCRIPTION_MAX_LENGTH,
  ROLE_NAME_MAX_LENGTH,
  type RoleOut,
  updateRole,
} from '@/api/roles';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { nameIssueText } from '@/components/iam/names';
import { roleCreateInput, type RoleForm, roleFormOf, roleUpdatePatch } from './roleRules';

defineOptions({ name: 'RoleFormDialog' });

/**
 * 新建 / 编辑角色：只填名称和描述，role 有值时为编辑。
 * 新建后页面选中新角色，在「权限」页签里勾选权限：哪些码能勾的规则只在那里实现一份。
 */
const props = withDefaults(
  defineProps<{
    role?: RoleOut;
  }>(),
  { role: undefined },
);

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [role: RoleOut];
}>();

/** 重名、名称不合规显示在名称下面，描述不合规显示在描述下面，其余错误用消息提示 */
const NAME_TAKEN = 'ROLE_NAME_TAKEN';
const DESCRIPTION_ROWS = 3;

const { t } = useI18n();
const form = reactive<RoleForm>(roleFormOf());
const errors = reactive({ name: '', description: '' });
const saving = ref(false);

const editing = computed(() => props.role !== undefined);
const title = computed(() => t(editing.value ? 'roles.form.editTitle' : 'roles.form.createTitle'));
const canSubmit = computed(() => form.name.trim() !== '');

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, roleFormOf(props.role));
      Object.assign(errors, { name: '', description: '' });
    }
  },
  { immediate: true },
);

watch(
  () => form.name,
  () => {
    errors.name = '';
  },
);

watch(
  () => form.description,
  () => {
    errors.description = '';
  },
);

/** 编辑时什么都没改就不发请求 */
function save(): Promise<RoleOut> {
  if (!props.role) {
    return createRole(roleCreateInput(form));
  }
  const patch = roleUpdatePatch(props.role, form);
  return Object.keys(patch).length > 0
    ? updateRole(props.role.id, patch)
    : Promise.resolve(props.role);
}

/** 描述在多行文本框里填写，允许换行 */
function validate(): boolean {
  errors.name = nameIssueText(form.name);
  errors.description = nameIssueText(form.description, { multiline: true });
  return errors.name === '' && errors.description === '';
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value || !validate()) {
    return;
  }
  saving.value = true;
  try {
    const role = await save();
    ElMessage.success(t(editing.value ? 'roles.saved' : 'roles.created'));
    visible.value = false;
    emit('saved', role);
  } catch (error) {
    errors.name = fieldProblem(error, NAME_TAKEN);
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
    <ElForm class="role-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('roles.form.name')" :error="errors.name" required>
        <ElInput v-model="form.name" name="name" :maxlength="ROLE_NAME_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('roles.form.description')" :error="errors.description">
        <ElInput
          v-model="form.description"
          name="description"
          type="textarea"
          :rows="DESCRIPTION_ROWS"
          :maxlength="ROLE_DESCRIPTION_MAX_LENGTH"
          resize="none"
        />
      </ElFormItem>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('roles.form.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.role-form {
  padding-top: 4px;
}
</style>
