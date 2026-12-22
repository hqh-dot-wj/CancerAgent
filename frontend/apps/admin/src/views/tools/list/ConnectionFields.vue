<script setup lang="ts">
import { ElFormItem, ElInput, ElRadio, ElRadioGroup } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { AuthKind } from '@/api/tools';
import type { HeaderRow } from '@/views/models/providers/headers';
import HeaderListEditor from '@/views/models/providers/HeaderListEditor.vue';
import {
  AUTH_KINDS,
  type ConnectionErrors,
  SECRET_MAX_LENGTH,
  SERVER_URL_MAX_LENGTH,
} from './toolForm';

/**
 * 地址和认证（注册对话框、更换连接共用）。地址、令牌、请求头的值都是密钥：密码框，只写不读。
 * 更换连接时地址和令牌留空表示不改，占位文字是已保存的脱敏提示；请求头带着已保存的名字，值不回显。
 */
defineOptions({ name: 'ConnectionFields' });

withDefaults(
  defineProps<{
    errors: ConnectionErrors;
    /** 地址的占位文字；更换时传脱敏后的旧地址 */
    urlPlaceholder?: string;
    /** 令牌的占位文字；更换时传脱敏提示 */
    tokenPlaceholder?: string;
    /** 更换时已保存的请求头名（值不回显） */
    storedHeaderNames?: readonly string[];
    /** 注册时地址、令牌必填；更换时留空表示不改 */
    required?: boolean;
  }>(),
  { urlPlaceholder: '', tokenPlaceholder: '', storedHeaderNames: () => [], required: true },
);

const serverUrl = defineModel<string>('serverUrl', { required: true });
const authKind = defineModel<AuthKind>('authKind', { required: true });
const token = defineModel<string>('token', { required: true });
const headers = defineModel<HeaderRow[]>('headers', { required: true });

const { t } = useI18n();
</script>

<template>
  <ElFormItem :label="t('tools.form.serverUrl')" :error="errors.serverUrl" :required="required">
    <ElInput
      v-model="serverUrl"
      name="server_url"
      type="password"
      show-password
      autocomplete="new-password"
      :placeholder="urlPlaceholder || t('tools.form.serverUrlPlaceholder')"
      :maxlength="SERVER_URL_MAX_LENGTH"
    />
  </ElFormItem>
  <ElFormItem :label="t('tools.form.auth')" required>
    <ElRadioGroup v-model="authKind" name="auth_kind">
      <ElRadio v-for="kind in AUTH_KINDS" :key="kind" :value="kind">
        {{ t(`tools.form.authKinds.${kind}`) }}
      </ElRadio>
    </ElRadioGroup>
  </ElFormItem>
  <ElFormItem
    v-if="authKind === 'bearer'"
    :label="t('tools.form.token')"
    :error="errors.token"
    :required="required"
  >
    <ElInput
      v-model="token"
      name="token"
      type="password"
      show-password
      autocomplete="new-password"
      :placeholder="tokenPlaceholder"
      :maxlength="SECRET_MAX_LENGTH"
    />
  </ElFormItem>
  <HeaderListEditor
    v-if="authKind === 'headers'"
    v-model="headers"
    required
    :error="errors.headers"
    :stored-names="storedHeaderNames"
  />
</template>
