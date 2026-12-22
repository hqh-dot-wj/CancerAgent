<script setup lang="ts">
import { ElFormItem, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ModelOut, ProviderOut } from '@/api/modelHub';
import EnumSelect from '../shared/EnumSelect.vue';
import { MODEL_TIERS, PROTOCOL_KINDS } from '../shared/options';
import { useFieldModels } from '../shared/useFieldModels';
import { type ModelForm, providerProtocolOf, upgradeChoices } from './modelForm';

defineOptions({ name: 'ModelOptionsFields' });

/**
 * 模型的「高级」项：档位、协议覆盖（占位显示不覆盖时用的协议）、升级模型（只有对话模型有）、
 * 默认参数与接口选项两个 JSON 文本框（提交前由弹窗校验，问题经 errors 挂到字段下）。新建和编辑共用。
 */
const props = withDefaults(
  defineProps<{
    /** 升级模型的候选来源 */
    models: readonly ModelOut[];
    providers: readonly ProviderOut[];
    errors?: { defaultParams: string; apiOptions: string };
  }>(),
  { errors: () => ({ defaultParams: '', apiOptions: '' }) },
);

const model = defineModel<ModelForm>({ required: true });

const JSON_ROWS = 4;

const { t } = useI18n();
const { fields } = useFieldModels(model);

const isLlm = computed(() => model.value.category === 'llm');
const longContextChoices = computed(() => upgradeChoices(props.models, 'longContext'));
const visionChoices = computed(() => upgradeChoices(props.models, 'vision'));
const protocolPlaceholder = computed(() => {
  const provider = props.providers.find((item) => item.id === model.value.providerId);
  const protocol = providerProtocolOf(provider, model.value.category);
  return protocol ? t(`models.protocol.${protocol}`) : '';
});
</script>

<template>
  <div class="model-options__row">
    <ElFormItem :label="t('models.list.form.tier')">
      <EnumSelect
        v-model="fields.tier"
        class="model-form__tier"
        :options="MODEL_TIERS"
        label-prefix="models.tier"
        :label="t('models.list.form.tier')"
      />
    </ElFormItem>
    <ElFormItem :label="t('models.list.form.protocolOverride')">
      <EnumSelect
        v-model="fields.protocolOverride"
        class="model-form__protocol"
        :options="PROTOCOL_KINDS"
        label-prefix="models.protocol"
        :label="t('models.list.form.protocolOverride')"
        :placeholder="protocolPlaceholder"
        clearable
      />
    </ElFormItem>
    <template v-if="isLlm">
      <ElFormItem :label="t('models.list.form.longContextUpgrade')">
        <ElSelect
          v-model="fields.longContextUpgradeId"
          class="model-form__long-context"
          placeholder=""
          :aria-label="t('models.list.form.longContextUpgrade')"
          value-on-clear=""
          clearable
          filterable
        >
          <ElOption
            v-for="item in longContextChoices"
            :key="item.id"
            :value="item.id"
            :label="`${item.display_name} · ${item.model_name}`"
          />
        </ElSelect>
      </ElFormItem>
      <ElFormItem :label="t('models.list.form.visionUpgrade')">
        <ElSelect
          v-model="fields.visionUpgradeId"
          class="model-form__vision"
          placeholder=""
          :aria-label="t('models.list.form.visionUpgrade')"
          value-on-clear=""
          clearable
          filterable
        >
          <ElOption
            v-for="item in visionChoices"
            :key="item.id"
            :value="item.id"
            :label="`${item.display_name} · ${item.model_name}`"
          />
        </ElSelect>
      </ElFormItem>
    </template>
  </div>
  <ElFormItem :label="t('models.list.form.defaultParams')" :error="errors.defaultParams">
    <ElInput
      v-model="fields.defaultParams"
      name="default_params"
      type="textarea"
      :rows="JSON_ROWS"
      placeholder="{}"
      resize="vertical"
      class="model-options__json"
    />
  </ElFormItem>
  <ElFormItem :label="t('models.list.form.apiOptions')" :error="errors.apiOptions">
    <ElInput
      v-model="fields.apiOptions"
      name="api_options"
      type="textarea"
      :rows="JSON_ROWS"
      placeholder="{}"
      resize="vertical"
      class="model-options__json"
    />
  </ElFormItem>
</template>

<style scoped lang="scss">
.model-options {
  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }

  &__json :deep(textarea) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
}
</style>
