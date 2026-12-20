<script setup lang="ts">
import { ElButton, ElDialog, ElMessage } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SubjectOut } from '@/api/directory';
import { showProblem } from '@/api/problem';
import { addRoleBinding, type BindingOut, type RoleOut } from '@/api/roles';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import SubjectPicker from '@/components/iam/SubjectPicker.vue';
import { useSessionStore } from '@/stores/session';
import { actorOf, bindableSubjectTypes, bindingExclusions, bindingInput } from './roleRules';

defineOptions({ name: 'RoleBindingAddDialog' });

/**
 * 给角色添加一个成员：能分配给部门的角色可选用户和部门，否则只能选用户；已经分配的和自己不能选。
 * 超级管理员角色提交前再确认一次（对方将拥有全部权限）。
 * 调用方负责：不能分配这个角色或没有 iam.directory.read 时不渲染打开它的按钮。
 */
const props = defineProps<{
  role: RoleOut;
  /** 已有的分配，用来排除 */
  bindings: BindingOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  added: [];
}>();

const { t } = useI18n();
const session = useSessionStore();
const selection = shallowRef<SubjectOut[]>([]);
const saving = ref(false);

const types = computed(() => bindableSubjectTypes(props.role));
const exclude = computed(() =>
  bindingExclusions(
    props.bindings.map((binding) => binding.subject),
    actorOf(session),
  ),
);
const picked = computed(() => bindingInput(selection.value[0]));
const grantMessage = computed(() =>
  t('roles.members.grantSuperAdmin', { name: selection.value[0]?.name ?? '' }),
);

async function add(): Promise<void> {
  if (!picked.value) {
    return;
  }
  await addRoleBinding(props.role.id, picked.value);
  ElMessage.success(t('roles.members.added'));
  visible.value = false;
  emit('added');
}

async function submit(): Promise<void> {
  saving.value = true;
  try {
    await add();
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('roles.members.add')"
    width="520px"
    append-to-body
    :close-on-click-modal="false"
    @closed="selection = []"
  >
    <SubjectPicker v-model="selection" :types="types" :exclude="exclude" />
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ConfirmAction
        v-if="role.is_system"
        :label="t('roles.members.submit')"
        :title="t('roles.members.add')"
        :message="grantMessage"
        type="primary"
        :disabled="!picked"
        @confirm="add"
      />
      <ElButton v-else type="primary" :disabled="!picked" :loading="saving" @click="submit">
        {{ t('roles.members.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
