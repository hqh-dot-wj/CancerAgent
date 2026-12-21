<script setup lang="ts">
import { ElFormItem, ElInput } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AuthType } from '@/api/modelHub';
import { BAIDU_AIP, needsSecret } from './providerForm';

defineOptions({ name: 'CredentialFields' });

/**
 * 凭据输入：一般是一个 API Key 密码框；百度 AIP 换成 API Key 和 Secret Key 两个，
 * 由 providerForm.secretValue 拼成 JSON。鉴权方式为「无」时不渲染。
 */
const props = withDefaults(
  defineProps<{
    authType: AuthType | '';
    /** 百度两项只填了一项时的提示，挂在 Secret Key 下面 */
    error?: string;
    required?: boolean;
  }>(),
  { error: '', required: false },
);

const apiKey = defineModel<string>('apiKey', { required: true });
const secretKey = defineModel<string>('secretKey', { required: true });

const { t } = useI18n();
const pair = computed(() => props.authType === BAIDU_AIP);
</script>

<template>
  <template v-if="needsSecret(authType)">
    <ElFormItem :label="t('models.providers.form.apiKey')" :required="required">
      <ElInput
        v-model="apiKey"
        name="api_key"
        type="password"
        show-password
        autocomplete="new-password"
      />
    </ElFormItem>
    <ElFormItem
      v-if="pair"
      :label="t('models.providers.form.secretKey')"
      :error="error"
      :required="required"
    >
      <ElInput
        v-model="secretKey"
        name="secret_key"
        type="password"
        show-password
        autocomplete="new-password"
      />
    </ElFormItem>
  </template>
</template>
