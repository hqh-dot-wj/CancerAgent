<script setup lang="ts">
import { ElFormItem, ElRadioButton, ElRadioGroup, ElSwitch } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { ParseMode } from '@/api/knowledge';
import ModelTargetSelect from '@/components/model/ModelTargetSelect.vue';
import { useDefaultModelPlaceholder } from '../modelDefaults';
import { PARSE_MODES } from './kbForm';

/**
 * 解析相关的三项：解析模式、允许外发解析（后果紧贴开关）、OCR 模型。
 * OCR 只有允许外发时才会调用，所以开关打开才出现 OCR 模型。新建弹窗和设置页签共用。
 */
defineOptions({ name: 'KbParseFields' });

withDefaults(defineProps<{ disabled?: boolean }>(), { disabled: false });

const parseMode = defineModel<ParseMode>('parseMode', { required: true });
const allowExternal = defineModel<boolean>('allowExternal', { required: true });
const ocrModel = defineModel<string | null>('ocrModel', { required: true });

const { t } = useI18n();
const ocrPlaceholder = useDefaultModelPlaceholder('ocr');
</script>

<template>
  <ElFormItem :label="t('kbBases.fields.parseMode')">
    <ElRadioGroup v-model="parseMode" name="parse_mode" :disabled="disabled">
      <ElRadioButton v-for="mode in PARSE_MODES" :key="mode" :value="mode">
        {{ t(`knowledge.parseMode.${mode}`) }}
      </ElRadioButton>
    </ElRadioGroup>
  </ElFormItem>
  <ElFormItem :label="t('kbBases.fields.allowExternalParse')">
    <div class="kb-parse-fields__switch">
      <ElSwitch
        v-model="allowExternal"
        name="allow_external_parse"
        :aria-label="t('kbBases.fields.allowExternalParse')"
        :disabled="disabled"
      />
      <span class="kb-parse-fields__hint">{{ t('kbBases.externalParseHint') }}</span>
    </div>
  </ElFormItem>
  <ElFormItem v-if="allowExternal" :label="t('kbBases.fields.ocrModel')">
    <ModelTargetSelect
      v-model="ocrModel"
      category="ocr_doc"
      :placeholder="ocrPlaceholder"
      :aria-label="t('kbBases.fields.ocrModel')"
      :disabled="disabled"
    />
  </ElFormItem>
</template>

<style scoped lang="scss">
.kb-parse-fields {
  &__switch {
    display: flex;
    gap: 8px;
    align-items: center;
  }

  &__hint {
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
  }
}
</style>
