<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElMessage } from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type ToolOut, updateToolConnection } from '@/api/tools';
import ConnectionFields from '../list/ConnectionFields.vue';
import { connectionPatch, hasErrors, replacementErrors, replacementForm } from '../list/toolForm';
import { toolProblemText } from '../problems';

/**
 * 更换连接（toolhub-v1.md 9.2 PUT /tools/{id}/connection）：地址、令牌留空表示不改，占位文字是已保存的
 * 脱敏提示；请求头只带已保存的名字，改请求头时每个值都要重填。后端先连一次，连上了才保存并立刻同步；
 * 连不上（502）、地址不允许（400）、被别人改过（412）的原因写在按钮旁。
 */
defineOptions({ name: 'ConnectionDialog' });

const props = defineProps<{
  tool: ToolOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [tool: ToolOut];
}>();

const { t } = useI18n();
const form = ref(replacementForm(props.tool.auth));
const errors = reactive({ serverUrl: '', token: '', headers: '' });
const saving = ref(false);
const submitError = ref('');
const patch = computed(() => connectionPatch(form.value, props.tool.auth));

watch(
  visible,
  (open) => {
    if (open) {
      form.value = replacementForm(props.tool.auth);
      Object.assign(errors, { serverUrl: '', token: '', headers: '' });
      submitError.value = '';
    }
  },
  { immediate: true },
);

watch(
  () => JSON.stringify(form.value),
  () => {
    Object.assign(errors, { serverUrl: '', token: '', headers: '' });
    submitError.value = '';
  },
);

async function save(): Promise<void> {
  const body = patch.value;
  Object.assign(errors, replacementErrors(form.value, props.tool.auth));
  if (!body || saving.value || hasErrors(errors)) {
    return;
  }
  saving.value = true;
  submitError.value = '';
  try {
    const saved = await updateToolConnection(props.tool, body);
    ElMessage.success(t('tools.toast.connectionReplaced'));
    visible.value = false;
    emit('saved', saved);
  } catch (error) {
    submitError.value = toolProblemText(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('tools.connection.replaceTitle')"
    width="600px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent="save">
      <ConnectionFields
        v-model:server-url="form.serverUrl"
        v-model:auth-kind="form.authKind"
        v-model:token="form.token"
        v-model:headers="form.headers"
        :errors="errors"
        :url-placeholder="tool.server_url_hint ?? ''"
        :token-placeholder="tool.auth.kind === 'bearer' ? (tool.auth.hint ?? '') : ''"
        :stored-header-names="tool.auth.header_names"
        :required="false"
      />
    </ElForm>
    <template #footer>
      <div class="connection-dialog__footer">
        <span v-if="submitError" class="connection-dialog__error" role="alert">
          {{ submitError }}
        </span>
        <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
        <ElButton type="primary" :loading="saving" :disabled="!patch" @click="save">
          {{ t('tools.connection.save') }}
        </ElButton>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.connection-dialog {
  &__footer {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
  }

  &__error {
    flex: 1;
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-danger);
    text-align: left;
  }
}
</style>
