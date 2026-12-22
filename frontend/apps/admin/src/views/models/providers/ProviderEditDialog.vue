<script setup lang="ts">
import {
  ElButton,
  ElCollapse,
  ElCollapseItem,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessage,
} from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type ProviderOut, type ProviderPresetOut, updateProvider } from '@/api/modelHub';
import { fieldProblem } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { hasChanges } from '../shared/patch';
import { headersIssue } from './headers';
import ProviderAdvancedFields from './ProviderAdvancedFields.vue';
import { headersTouched, providerChanges, providerFormFrom } from './providerEdit';
import ProviderFields from './ProviderFields.vue';
import { CUSTOM_HEADERS, type ProviderForm, providerFormReady } from './providerForm';

defineOptions({ name: 'ProviderEditDialog' });

/**
 * 编辑供应商：复用新建的字段组件；预设、托管类型、鉴权方式只读，凭据在详情里管理。
 * 只提交改过的字段。请求头回显名称、值不回显：没动过不提交，动过就整组替换。
 */
const props = defineProps<{
  provider: ProviderOut;
  presets: readonly ProviderPresetOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [provider: ProviderOut];
}>();

const ADVANCED = 'advanced';
const HEADERS_REQUIRED = 'MODEL_CUSTOM_HEADERS_REQUIRED';

const { t } = useI18n();
const form = ref<ProviderForm>(providerFormFrom(props.provider));
const headersError = ref('');
const expanded = ref<string[]>([]);
const saving = ref(false);

const presetName = computed(
  () =>
    props.presets.find((item) => item.key === props.provider.preset_key)?.display_name ??
    props.provider.preset_key,
);
const changes = computed(() => providerChanges(props.provider, form.value));
const canSubmit = computed(() => providerFormReady(form.value) && hasChanges(changes.value));

watch(
  visible,
  (open) => {
    if (open) {
      form.value = providerFormFrom(props.provider);
      headersError.value = '';
      expanded.value = [];
    }
  },
  { immediate: true },
);

watch(
  () => form.value.headers,
  () => {
    headersError.value = '';
  },
);

/** 动过的请求头每行都要有值；请求头在「高级」里时（鉴权方式不是自定义请求头）展开它 */
function headersValid(): boolean {
  const { headers, authType } = form.value;
  if (!headersTouched(props.provider, headers)) {
    return true;
  }
  const required = authType === CUSTOM_HEADERS;
  const issue = headersIssue(headers, required);
  if (!issue) {
    return true;
  }
  headersError.value = t(`models.providers.headers.${issue}`);
  if (!required) {
    expanded.value = [ADVANCED];
  }
  return false;
}

async function submit(): Promise<void> {
  if (!canSubmit.value || saving.value || !headersValid()) {
    return;
  }
  saving.value = true;
  try {
    const saved = await updateProvider(props.provider.id, changes.value);
    ElMessage.success(t('models.toast.saved'));
    visible.value = false;
    emit('saved', saved);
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
    :title="t('models.providers.form.editTitle')"
    width="600px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="provider-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.providers.form.preset')">
        <ElInput :model-value="presetName" name="preset" disabled />
      </ElFormItem>
      <ProviderFields
        v-model="form"
        :headers-error="headersError"
        :stored-headers="provider.custom_header_names"
        editing
      />
      <ElCollapse v-model="expanded">
        <ElCollapseItem :title="t('models.advanced')" :name="ADVANCED">
          <ProviderAdvancedFields
            v-model="form"
            :headers-error="headersError"
            :stored-headers="provider.custom_header_names"
            editing
          />
        </ElCollapseItem>
      </ElCollapse>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
        {{ t('models.actions.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.provider-form {
  padding-top: 4px;
}
</style>
