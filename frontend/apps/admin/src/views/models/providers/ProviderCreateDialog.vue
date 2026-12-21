<script setup lang="ts">
import {
  ElButton,
  ElCollapse,
  ElCollapseItem,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
  ElOption,
  ElSelect,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { createProvider, type ProviderOut, type ProviderPresetOut } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { AUTH_TYPES, DATA_RESIDENCIES, PROTOCOL_KINDS } from '../shared/options';
import CredentialFields from './CredentialFields.vue';
import {
  BURST_MAX,
  NAME_MAX_LENGTH,
  providerCreateInput,
  type ProviderForm,
  providerFormOf,
  providerFormReady,
  secretValue,
  URL_MAX_LENGTH,
  withPreset,
} from './providerForm';

defineOptions({ name: 'ProviderCreateDialog' });

/**
 * 新建供应商：先选预设，带出默认地址、鉴权方式、协议、驻留（都可以改）；
 * 初始凭据可留空，之后在详情里添加。「高级」里是重排地址、代理和限流。
 */
const props = defineProps<{
  presets: readonly ProviderPresetOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [provider: ProviderOut];
}>();

const { t } = useI18n();
const form = reactive<ProviderForm>(providerFormOf());
const secretError = ref('');
const saving = ref(false);

const preset = computed(() => props.presets.find((item) => item.key === form.presetKey));
const canSubmit = computed(() => providerFormReady(form));

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, providerFormOf());
      secretError.value = '';
    }
  },
  { immediate: true },
);

watch(
  () => [form.authType, form.secret.apiKey, form.secret.secretKey],
  () => {
    secretError.value = '';
  },
);

function pickPreset(key: string): void {
  const next = props.presets.find((item) => item.key === key);
  if (next) {
    Object.assign(form, withPreset(form, next));
  }
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value) {
    return;
  }
  if (secretValue(form.authType, form.secret) === undefined) {
    secretError.value = t('models.providers.form.secretPair');
    return;
  }
  saving.value = true;
  try {
    const provider = await createProvider(providerCreateInput(form));
    ElMessage.success(t('models.created'));
    visible.value = false;
    emit('created', provider);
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
    :title="t('models.providers.form.title')"
    width="560px"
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
      <ElFormItem :label="t('models.providers.form.name')" required>
        <ElInput v-model="form.name" name="name" :maxlength="NAME_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('models.providers.form.baseUrl')" required>
        <ElInput v-model="form.baseUrl" name="base_url" :maxlength="URL_MAX_LENGTH" />
      </ElFormItem>
      <div class="provider-form__row">
        <ElFormItem :label="t('models.providers.form.authType')" required>
          <ElSelect
            v-model="form.authType"
            class="provider-form__auth"
            placeholder=""
            :aria-label="t('models.providers.form.authType')"
          >
            <ElOption
              v-for="value in AUTH_TYPES"
              :key="value"
              :value="value"
              :label="t(`models.authType.${value}`)"
            />
          </ElSelect>
        </ElFormItem>
        <ElFormItem :label="t('models.providers.form.protocol')" required>
          <ElSelect
            v-model="form.chatProtocol"
            class="provider-form__protocol"
            placeholder=""
            :aria-label="t('models.providers.form.protocol')"
          >
            <ElOption
              v-for="value in PROTOCOL_KINDS"
              :key="value"
              :value="value"
              :label="t(`models.protocol.${value}`)"
            />
          </ElSelect>
        </ElFormItem>
        <ElFormItem :label="t('models.providers.form.residency')" required>
          <ElSelect
            v-model="form.dataResidency"
            class="provider-form__residency"
            placeholder=""
            :aria-label="t('models.providers.form.residency')"
          >
            <ElOption
              v-for="value in DATA_RESIDENCIES"
              :key="value"
              :value="value"
              :label="t(`models.residency.${value}`)"
            />
          </ElSelect>
        </ElFormItem>
      </div>
      <CredentialFields
        v-model:api-key="form.secret.apiKey"
        v-model:secret-key="form.secret.secretKey"
        :auth-type="form.authType"
        :error="secretError"
      />
      <ElCollapse>
        <ElCollapseItem :title="t('models.advanced')" name="advanced">
          <ElFormItem v-if="preset?.rerank_protocol" :label="t('models.providers.form.rerankUrl')">
            <ElInput v-model="form.rerankUrl" name="rerank_url" :maxlength="URL_MAX_LENGTH" />
          </ElFormItem>
          <ElFormItem :label="t('models.providers.form.proxyUrl')">
            <ElInput v-model="form.proxyUrl" name="proxy_url" :maxlength="URL_MAX_LENGTH" />
          </ElFormItem>
          <div class="provider-form__row">
            <ElFormItem :label="t('models.providers.form.rpm')">
              <ElInputNumber
                v-model="form.rpm"
                name="rpm"
                :min="1"
                :precision="0"
                :value-on-clear="null"
                controls-position="right"
              />
            </ElFormItem>
            <ElFormItem :label="t('models.providers.form.burst')">
              <ElInputNumber
                v-model="form.burst"
                name="burst"
                :min="1"
                :max="BURST_MAX"
                :precision="0"
                :value-on-clear="null"
                controls-position="right"
              />
            </ElFormItem>
          </div>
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

  &__row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
    gap: 0 12px;
  }

  &__preset {
    width: 100%;
  }
}
</style>
