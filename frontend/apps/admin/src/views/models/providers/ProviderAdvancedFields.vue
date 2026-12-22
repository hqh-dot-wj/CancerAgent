<script setup lang="ts">
import { ElFormItem, ElInput, ElInputNumber } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { HostingType } from '@/api/modelHub';
import EnumSelect from '../shared/EnumSelect.vue';
import { DIALECTS, HOSTING_TYPES, PROTOCOL_KINDS } from '../shared/options';
import RateLimitFields from '../shared/RateLimitFields.vue';
import { useFieldModels } from '../shared/useFieldModels';
import HeaderListEditor from './HeaderListEditor.vue';
import {
  CUSTOM_HEADERS,
  EMBED_BATCH_MAX,
  EMBED_BATCH_MIN,
  lockedHostingTypes,
  type ProviderForm,
  URL_MAX_LENGTH,
} from './providerForm';

defineOptions({ name: 'ProviderAdvancedFields' });

/**
 * 供应商的「高级」项：托管类型、方言、向量与重排协议、重排地址（有重排协议时）、代理、
 * 限流、批量上限，以及可选的附加请求头（鉴权方式为自定义请求头时它在基本项里）。
 * 新建和编辑共用，外面的折叠面板由弹窗提供；编辑时托管类型不能改，只读展示。
 * 新建时限流留空就用预设的默认限流（defaultRateLimits），占位显示它。
 */
const props = withDefaults(
  defineProps<{
    /** 预设的托管类型：云厂商预设不能改成自建 */
    presetHosting?: HostingType;
    headersError?: string;
    editing?: boolean;
    /** 已保存的请求头名称（值不回显） */
    storedHeaders?: readonly string[];
    defaultRateLimits?: Readonly<Record<string, number>>;
  }>(),
  {
    presetHosting: undefined,
    headersError: '',
    editing: false,
    storedHeaders: () => [],
    defaultRateLimits: () => ({}),
  },
);

const model = defineModel<ProviderForm>({ required: true });

const { t } = useI18n();
const { fields } = useFieldModels(model);
const lockedHosting = computed(() => lockedHostingTypes(props.presetHosting));
const customHeaders = computed(() => model.value.authType === CUSTOM_HEADERS);
</script>

<template>
  <div class="provider-advanced__row">
    <ElFormItem :label="t('models.providers.form.hosting')">
      <EnumSelect
        v-model="fields.hostingType"
        class="provider-form__hosting"
        :options="HOSTING_TYPES"
        :disabled-options="lockedHosting"
        label-prefix="models.hosting"
        :label="t('models.providers.form.hosting')"
        :disabled="editing"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.providers.form.dialect')">
      <EnumSelect
        v-model="fields.dialect"
        class="provider-form__dialect"
        :options="DIALECTS"
        label-prefix="models.dialect"
        :label="t('models.providers.form.dialect')"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.providers.form.embedProtocol')">
      <EnumSelect
        v-model="fields.embedProtocol"
        class="provider-form__embed-protocol"
        :options="PROTOCOL_KINDS"
        label-prefix="models.protocol"
        :label="t('models.providers.form.embedProtocol')"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.providers.form.rerankProtocol')">
      <EnumSelect
        v-model="fields.rerankProtocol"
        class="provider-form__rerank-protocol"
        :options="PROTOCOL_KINDS"
        label-prefix="models.protocol"
        :label="t('models.providers.form.rerankProtocol')"
      />
    </ElFormItem>
  </div>
  <ElFormItem v-if="fields.rerankProtocol" :label="t('models.providers.form.rerankUrl')">
    <ElInput v-model="fields.rerankUrl" name="rerank_url" :maxlength="URL_MAX_LENGTH" />
  </ElFormItem>
  <ElFormItem :label="t('models.providers.form.proxyUrl')">
    <ElInput v-model="fields.proxyUrl" name="proxy_url" :maxlength="URL_MAX_LENGTH" />
  </ElFormItem>
  <div class="provider-advanced__row">
    <RateLimitFields
      v-model:rpm="fields.rpm"
      v-model:burst="fields.burst"
      :defaults="defaultRateLimits"
    />
    <ElFormItem :label="t('models.providers.form.embedBatchLimit')">
      <ElInputNumber
        v-model="fields.embedBatchLimit"
        name="embed_batch_limit"
        :aria-label="t('models.providers.form.embedBatchLimit')"
        :min="EMBED_BATCH_MIN"
        :max="EMBED_BATCH_MAX"
        :precision="0"
        :value-on-clear="null"
        controls-position="right"
      />
    </ElFormItem>
  </div>
  <HeaderListEditor
    v-if="!customHeaders"
    v-model="fields.headers"
    :error="headersError"
    :stored-names="storedHeaders"
  />
</template>

<style scoped lang="scss">
.provider-advanced {
  &__row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
    gap: 0 12px;
  }
}
</style>
