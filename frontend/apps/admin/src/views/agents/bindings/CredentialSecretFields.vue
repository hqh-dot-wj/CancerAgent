<script setup lang="ts">
import { ElFormItem, ElInput } from 'element-plus';
import { useI18n } from 'vue-i18n';
import {
  type CredentialKind,
  SECRET_MAX_LENGTH,
  type SecretDraft,
  USERNAME_MAX_LENGTH,
} from './credentialForm';

/**
 * HTTP 凭据的密钥（只写不读）：bearer 是令牌，basic 是用户名和密码，header 是值。
 * 密钥都用密码框，不让浏览器自动填。error（服务端说缺密钥）显示在令牌、密码或值下。
 */
defineOptions({ name: 'CredentialSecretFields' });

withDefaults(defineProps<{ kind: CredentialKind; error?: string }>(), { error: '' });

const secret = defineModel<SecretDraft>({ required: true });

const { t } = useI18n();

function set(key: keyof SecretDraft, value: string): void {
  secret.value = { ...secret.value, [key]: value };
}
</script>

<template>
  <ElFormItem
    v-if="kind === 'bearer'"
    :label="t('agentTools.credentials.token')"
    :error="error"
    required
  >
    <ElInput
      :model-value="secret.token"
      name="token"
      type="password"
      show-password
      autocomplete="new-password"
      :maxlength="SECRET_MAX_LENGTH"
      @update:model-value="set('token', $event)"
    />
  </ElFormItem>
  <template v-else-if="kind === 'basic'">
    <ElFormItem :label="t('agentTools.credentials.username')" required>
      <ElInput
        :model-value="secret.username"
        name="username"
        autocomplete="off"
        :maxlength="USERNAME_MAX_LENGTH"
        @update:model-value="set('username', $event)"
      />
    </ElFormItem>
    <ElFormItem :label="t('agentTools.credentials.password')" :error="error" required>
      <ElInput
        :model-value="secret.password"
        name="password"
        type="password"
        show-password
        autocomplete="new-password"
        :maxlength="SECRET_MAX_LENGTH"
        @update:model-value="set('password', $event)"
      />
    </ElFormItem>
  </template>
  <ElFormItem v-else :label="t('agentTools.credentials.value')" :error="error" required>
    <ElInput
      :model-value="secret.value"
      name="value"
      type="password"
      show-password
      autocomplete="new-password"
      :maxlength="SECRET_MAX_LENGTH"
      @update:model-value="set('value', $event)"
    />
  </ElFormItem>
</template>
