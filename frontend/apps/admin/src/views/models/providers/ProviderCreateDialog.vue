<script setup lang="ts">
import {
  ElButton,
  ElCollapse,
  ElCollapseItem,
  ElDialog,
  ElForm,
  ElFormItem,
  ElMessage,
  ElOption,
  ElSelect,
} from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { createProvider, type ProviderOut, type ProviderPresetOut } from '@/api/modelHub';
import { fieldProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import CredentialFields from './CredentialFields.vue';
import { headersIssue } from './headers';
import ProviderAdvancedFields from './ProviderAdvancedFields.vue';
import ProviderFields from './ProviderFields.vue';
import {
  CUSTOM_HEADERS,
  providerCreateInput,
  type ProviderForm,
  providerFormOf,
  providerFormReady,
  secretValue,
  withPreset,
} from './providerForm';

defineOptions({ name: 'ProviderCreateDialog' });

/**
 * 新建供应商：先选预设，带出默认的地址、鉴权方式、各协议、方言、托管类型、驻留和批量上限
 * （都可以改）；初始凭据可留空，之后在详情里添加。鉴权方式为自定义请求头时不填 API Key，
 * 改填至少一个请求头。
 */
const props = defineProps<{
  presets: readonly ProviderPresetOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [provider: ProviderOut];
}>();

const ADVANCED = 'advanced';
const HEADERS_REQUIRED = 'MODEL_CUSTOM_HEADERS_REQUIRED';

const { t } = useI18n();
const form = ref<ProviderForm>(providerFormOf());
const secretError = ref('');
const headersError = ref('');
const expanded = ref<string[]>([]);
const saving = ref(false);

const preset = computed(() => props.presets.find((item) => item.key === form.value.presetKey));
const canSubmit = computed(() => providerFormReady(form.value));

watch(
  visible,
  (open) => {
    if (open) {
      form.value = providerFormOf();
      secretError.value = '';
      headersError.value = '';
      expanded.value = [];
    }
  },
  { immediate: true },
);

watch(
  [() => form.value.authType, () => form.value.secret.apiKey, () => form.value.secret.secretKey],
  () => {
    secretError.value = '';
  },
);

watch([() => form.value.authType, () => form.value.headers], () => {
  headersError.value = '';
});

function pickPreset(key: string): void {
  const next = props.presets.find((item) => item.key === key);
  if (next) {
    form.value = withPreset(form.value, next);
  }
}

/** 提交前检查凭据与请求头；问题挂在字段下，请求头在「高级」里时展开它 */
function validateFields(): boolean {
  const current = form.value;
  if (secretValue(current.authType, current.secret) === undefined) {
    secretError.value = t('models.providers.form.secretPair');
    return false;
  }
  const required = current.authType === CUSTOM_HEADERS;
  const issue = headersIssue(current.headers, required);
  if (issue) {
    headersError.value = t(`models.providers.headers.${issue}`);
    expanded.value = required ? expanded.value : [ADVANCED];
    return false;
  }
  return true;
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value || !validateFields()) {
    return;
  }
  saving.value = true;
  try {
    const provider = await createProvider(providerCreateInput(form.value));
    ElMessage.success(t('models.created'));
    visible.value = false;
    emit('created', provider);
  } catch (error) {
    headersError.value = fieldProblem(error, HEADERS_REQUIRED);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('models.providers.form.title')"
    width="600px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="provider-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.providers.form.preset')" required>
        <ElSelect
          :model-value="form.presetKey"
          class="provider-form__preset"
          placeholder=""
          :aria-label="t('models.providers.form.preset')"
          filterable
          @update:model-value="pickPreset"
        >
          <ElOption v-for="p in presets" :key="p.key" :value="p.key" :label="p.display_name" />
        </ElSelect>
      </ElFormItem>
      <ProviderFields v-model="form" :headers-error="headersError">
        <CredentialFields
          v-model:api-key="form.secret.apiKey"
          v-model:secret-key="form.secret.secretKey"
          :auth-type="form.authType"
          :error="secretError"
        />
      </ProviderFields>
      <ElCollapse v-model="expanded">
        <ElCollapseItem :title="t('models.advanced')" :name="ADVANCED">
          <ProviderAdvancedFields
            v-model="form"
            :preset-hosting="preset?.hosting_type"
            :headers-error="headersError"
            :default-rate-limits="preset?.default_rate_limits"
          />
        </ElCollapseItem>
      </ElCollapse>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('models.providers.form.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.provider-form {
  padding-top: 4px;

  &__preset {
    width: 100%;
  }
}
</style>
