<script setup lang="ts">
import { ElFormItem, ElInput } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import EnumSelect from '../shared/EnumSelect.vue';
import { AUTH_TYPES, DATA_RESIDENCIES, PROTOCOL_KINDS } from '../shared/options';
import { useFieldModels } from '../shared/useFieldModels';
import HeaderListEditor from './HeaderListEditor.vue';
import { CUSTOM_HEADERS, NAME_MAX_LENGTH, type ProviderForm, URL_MAX_LENGTH } from './providerForm';

defineOptions({ name: 'ProviderFields' });

/**
 * 供应商的基本项：名称、地址、鉴权方式、对话协议、驻留。新建和编辑共用。
 * 默认插槽放在鉴权方式后面（新建时是初始凭据）；鉴权方式为自定义请求头时，
 * 请求头编辑器出现在这里并且必填，「高级」里就不再出现。
 * 编辑时鉴权方式不能改，只读展示；storedHeaders 是已保存的请求头名称（值不回显）。
 */
withDefaults(
  defineProps<{
    headersError?: string;
    editing?: boolean;
    storedHeaders?: readonly string[];
  }>(),
  { headersError: '', editing: false, storedHeaders: () => [] },
);

const model = defineModel<ProviderForm>({ required: true });

defineSlots<{
  default?: () => unknown;
}>();

const { t } = useI18n();
const { fields } = useFieldModels(model);
const customHeaders = computed(() => model.value.authType === CUSTOM_HEADERS);
</script>

<template>
  <ElFormItem :label="t('models.providers.form.name')" required>
    <ElInput v-model="fields.name" name="name" :maxlength="NAME_MAX_LENGTH" />
  </ElFormItem>
  <ElFormItem :label="t('models.providers.form.baseUrl')" required>
    <ElInput v-model="fields.baseUrl" name="base_url" :maxlength="URL_MAX_LENGTH" />
  </ElFormItem>
  <div class="provider-fields__row">
    <ElFormItem :label="t('models.providers.form.authType')" required>
      <EnumSelect
        v-model="fields.authType"
        class="provider-form__auth"
        :options="AUTH_TYPES"
        label-prefix="models.authType"
        :label="t('models.providers.form.authType')"
        :disabled="editing"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.providers.form.protocol')" required>
      <EnumSelect
        v-model="fields.chatProtocol"
        class="provider-form__protocol"
        :options="PROTOCOL_KINDS"
        label-prefix="models.protocol"
        :label="t('models.providers.form.protocol')"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.providers.form.residency')" required>
      <EnumSelect
        v-model="fields.dataResidency"
        class="provider-form__residency"
        :options="DATA_RESIDENCIES"
        label-prefix="models.residency"
        :label="t('models.providers.form.residency')"
      />
    </ElFormItem>
  </div>
  <slot />
  <HeaderListEditor
    v-if="customHeaders"
    v-model="fields.headers"
    :error="headersError"
    :stored-names="storedHeaders"
    required
  />
</template>

<style scoped lang="scss">
.provider-fields {
  &__row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
    gap: 0 12px;
  }
}
</style>
