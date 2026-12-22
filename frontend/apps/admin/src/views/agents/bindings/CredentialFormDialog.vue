<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElRadioButton,
  ElRadioGroup,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage } from '@/api/problem';
import {
  createHttpCredential,
  type HttpCredentialOut,
  updateHttpCredential,
} from '@/api/toolBindings';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { newIdempotencyKey } from '@/views/agents/list/agentForm';
import {
  CREDENTIAL_KINDS,
  CREDENTIAL_NAME_MAX_LENGTH,
  credentialErrors,
  credentialFormFilled,
  credentialFormOf,
  type CredentialMode,
  credentialUnchanged,
  originChanged,
  createCredentialPayload,
  editCredentialPayload,
  emptyCredentialForm,
  HEADER_NAME_MAX_LENGTH,
  ORIGIN_MAX_LENGTH,
  rotateCredentialPayload,
} from './credentialForm';
import CredentialSecretFields from './CredentialSecretFields.vue';

/**
 * 新建、编辑 HTTP 凭据，或更换它的密钥（admin-agent-v1.md 第 4.4 节「HTTP 凭据」）：
 * - 新建：名称、类型、请求头名（自定义请求头时）、目标源、密钥；Idempotency-Key 在打开时生成一次；
 * - 编辑：名称、目标源（类型、请求头名创建后不能改，显示出来但不可改）；目标源改了时密钥变成必填
 *   （后端要求同时带密钥，否则 400 CREDENTIAL_SECRET_REQUIRED），没改时不带密钥；
 * - 更换密钥：只填密钥。
 * 密钥用密码框，只写不读。重名、请求头名不允许、缺密钥时挂到那个字段下，其余错误显示在表单底部。
 */
defineOptions({ name: 'CredentialFormDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  agentId: string;
  mode: CredentialMode;
  /** 编辑、更换密钥的那一个；新建时为 null */
  credential: HttpCredentialOut | null;
}>();

const emit = defineEmits<{ saved: [credential: HttpCredentialOut] }>();

const { t } = useI18n();
const form = reactive(emptyCredentialForm());
const errors = reactive({ name: '', origin: '', headerName: '', secret: '' });
const formError = ref('');
const submitting = ref(false);
let idempotencyKey = '';

const creating = computed(() => props.mode === 'create');
/** 编辑时改了目标源，或服务端说要带密钥 */
const secretForced = ref(false);
const withSecret = computed(
  () =>
    props.mode !== 'edit' ||
    secretForced.value ||
    (props.credential !== null && originChanged(form, props.credential)),
);
// 编辑时什么都没改就不用提交
const filled = computed(
  () =>
    credentialFormFilled(form, props.mode, withSecret.value) &&
    !(props.mode === 'edit' && props.credential && credentialUnchanged(form, props.credential)),
);
const title = computed(() => t(`agentTools.credentials.${props.mode}Title`));

watch(
  visible,
  (open) => {
    if (open) {
      idempotencyKey = newIdempotencyKey();
      Object.assign(
        form,
        props.credential ? credentialFormOf(props.credential) : emptyCredentialForm(),
      );
    }
  },
  { immediate: true },
);

function validate(): boolean {
  const found = credentialErrors(form, props.mode);
  Object.assign(errors, found);
  return !found.name && !found.origin;
}

function save(): Promise<HttpCredentialOut> {
  if (props.mode === 'create' || !props.credential) {
    return createHttpCredential(props.agentId, createCredentialPayload(form), idempotencyKey);
  }
  const body =
    props.mode === 'edit'
      ? editCredentialPayload(form, props.credential, withSecret.value)
      : rotateCredentialPayload(form);
  return updateHttpCredential(props.agentId, props.credential, body);
}

/** 挂到字段下的错误码 */
const FIELD_CODES: Readonly<Record<string, keyof typeof errors>> = {
  HTTP_CREDENTIAL_NAME_DUPLICATE: 'name',
  HEADER_NOT_ALLOWED: 'headerName',
  CREDENTIAL_SECRET_REQUIRED: 'secret',
};

/** 重名、请求头名不允许、缺密钥挂到那个字段下，其余放在表单底部 */
function showFailure(failure: unknown): void {
  const field = FIELD_CODES[problemCode(failure) ?? ''];
  if (field === 'secret') {
    secretForced.value = true;
  }
  if (field) {
    errors[field] = problemMessage(failure);
  } else {
    formError.value = problemMessage(failure);
  }
}

async function submit(): Promise<void> {
  if (!filled.value || submitting.value || !validate()) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    const saved = await save();
    visible.value = false;
    emit('saved', saved);
  } catch (failure) {
    showFailure(failure);
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  Object.assign(form, emptyCredentialForm());
  Object.assign(errors, { name: '', origin: '', headerName: '', secret: '' });
  formError.value = '';
  secretForced.value = false;
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="title"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <template v-if="mode !== 'rotate'">
        <ElFormItem :label="t('agentTools.credentials.name')" :error="errors.name" required>
          <ElInput
            v-model="form.name"
            name="name"
            autocomplete="off"
            :maxlength="CREDENTIAL_NAME_MAX_LENGTH"
            @input="errors.name = ''"
          />
        </ElFormItem>
        <ElFormItem :label="t('agentTools.credentials.kind')" required>
          <ElRadioGroup v-model="form.kind" name="kind" :disabled="!creating">
            <ElRadioButton v-for="kind in CREDENTIAL_KINDS" :key="kind" :value="kind">
              {{ t(`agentTools.credentials.kinds.${kind}`) }}
            </ElRadioButton>
          </ElRadioGroup>
        </ElFormItem>
        <ElFormItem
          v-if="form.kind === 'header'"
          :label="t('agentTools.credentials.headerName')"
          :error="errors.headerName"
          required
        >
          <ElInput
            v-model="form.headerName"
            name="header_name"
            autocomplete="off"
            :disabled="!creating"
            :maxlength="HEADER_NAME_MAX_LENGTH"
            @input="errors.headerName = ''"
          />
        </ElFormItem>
        <ElFormItem :label="t('agentTools.credentials.origin')" :error="errors.origin" required>
          <ElInput
            v-model="form.origin"
            name="allowed_origin"
            autocomplete="off"
            placeholder="https://api.example.com"
            :maxlength="ORIGIN_MAX_LENGTH"
            @input="errors.origin = ''"
          />
        </ElFormItem>
      </template>
      <CredentialSecretFields
        v-if="withSecret"
        v-model="form.secret"
        :kind="form.kind"
        :error="errors.secret"
        @update:model-value="errors.secret = ''"
      />
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!filled" @click="submit">
        {{ t('agentTools.credentials.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
