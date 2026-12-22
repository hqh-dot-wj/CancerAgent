<script setup lang="ts">
import { ElFormItem, ElInput } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { type CredentialDraft, type CredentialShape, SECRET_MAX_LENGTH } from './bindingForm';

/**
 * 每个绑定自带的凭据（toolhub-v1.md 9.2 的 config_override）：工具的认证方式是 bearer 时填令牌，
 * 是 headers 时按工具的请求头名逐个填。都用密码框，只写不读。
 */
defineOptions({ name: 'BindingCredentialFields' });

defineProps<{ shape: CredentialShape }>();

const draft = defineModel<CredentialDraft>({ required: true });

const { t } = useI18n();

function setToken(value: string): void {
  draft.value = { ...draft.value, token: value };
}

function setHeader(name: string, value: string): void {
  draft.value = { ...draft.value, headers: { ...draft.value.headers, [name]: value } };
}
</script>

<template>
  <ElFormItem v-if="shape.kind === 'token'" :label="t('agentTools.dialog.token')" required>
    <ElInput
      :model-value="draft.token"
      name="token"
      type="password"
      show-password
      autocomplete="new-password"
      :maxlength="SECRET_MAX_LENGTH"
      @update:model-value="setToken"
    />
  </ElFormItem>
  <template v-else>
    <ElFormItem v-for="name in shape.names" :key="name" :label="name" required>
      <ElInput
        :model-value="draft.headers[name] ?? ''"
        :name="`header:${name}`"
        type="password"
        show-password
        autocomplete="new-password"
        :maxlength="SECRET_MAX_LENGTH"
        @update:model-value="setHeader(name, $event)"
      />
    </ElFormItem>
  </template>
</template>
