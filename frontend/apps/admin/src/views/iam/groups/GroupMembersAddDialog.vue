<script setup lang="ts">
import { ElButton, ElDialog, ElMessage } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SearchableSubjectType, SubjectOut } from '@/api/directory';
import { addGroupMembers, GROUP_MEMBERS_ADD_MAX } from '@/api/groups';
import { showProblem } from '@/api/problem';
import SubjectPicker from '@/components/iam/SubjectPicker.vue';
import type { SubjectRef } from '@/components/iam/subject';
import { useSessionStore } from '@/stores/session';

defineOptions({ name: 'GroupMembersAddDialog' });

/**
 * 往部门里加直属成员：只能选用户、不能选自己（后端不允许自己调整自己的部门），
 * 一次最多 GROUP_MEMBERS_ADD_MAX 个，由选择器的 multiple-limit 限制。
 * 调用方负责：没有 iam.group.manage 和 iam.directory.read 时不渲染打开它的按钮。
 */
const props = defineProps<{
  groupId: string;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  added: [];
}>();

const USER_ONLY: SearchableSubjectType[] = ['user'];

const { t } = useI18n();
const session = useSessionStore();
const selection = shallowRef<SubjectOut[]>([]);
const saving = ref(false);

const exclude = computed<SubjectRef[]>(() =>
  session.me ? [{ subject_type: 'user', subject_id: session.me.user.id }] : [],
);

async function submit(): Promise<void> {
  saving.value = true;
  try {
    const userIds = selection.value.map((subject) => subject.subject_id);
    await addGroupMembers(props.groupId, userIds);
    ElMessage.success(t('groups.members.added'));
    visible.value = false;
    emit('added');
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
    :title="t('groups.members.add')"
    width="520px"
    append-to-body
    :close-on-click-modal="false"
    @closed="selection = []"
  >
    <SubjectPicker
      v-model="selection"
      :types="USER_ONLY"
      multiple
      :exclude="exclude"
      :multiple-limit="GROUP_MEMBERS_ADD_MAX"
    />
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="selection.length === 0" :loading="saving" @click="submit">
        {{ t('groups.members.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
