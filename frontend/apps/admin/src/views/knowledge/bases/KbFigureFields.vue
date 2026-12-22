<script setup lang="ts">
import { ElFormItem, ElInputNumber, ElSwitch } from 'element-plus';
import { computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import ModelTargetSelect from '@/components/model/ModelTargetSelect.vue';
import { useDefaultModelPlaceholder } from '../modelDefaults';
import { FIGURE_MAX_DEFAULT, FIGURE_MAX_LOWER, FIGURE_MAX_UPPER, type FigureMode } from './kbForm';

/**
 * 图片理解三项：开关（后果紧贴开关）、视觉模型（只列能看图的）、每份文档最多识别张数。
 * 图片会发给外部模型，和 OCR 共用「允许外发解析」：外发关着时这一组不出现；外发一关，
 * 图片理解跟着关（否则保存会被后端以 FIGURE_REQUIRES_EXTERNAL_PARSE 拒绝）。
 * 开关打开才出现模型和张数。新建弹窗和设置页签共用。
 */
defineOptions({ name: 'KbFigureFields' });

const props = withDefaults(
  defineProps<{
    allowExternal: boolean;
    /** 视觉模型下的错误（后端 FIGURE_MODEL_REQUIRED、FIGURE_MODEL_NOT_VISION） */
    modelError?: string;
    disabled?: boolean;
  }>(),
  { modelError: '', disabled: false },
);

const figureMode = defineModel<FigureMode>('figureMode', { required: true });
const figureModel = defineModel<string | null>('figureModel', { required: true });
const figureMax = defineModel<number>('figureMax', { required: true });

const { t } = useI18n();
const modelPlaceholder = useDefaultModelPlaceholder('figure');

const describing = computed({
  get: () => figureMode.value === 'describe',
  set: (on: boolean) => {
    figureMode.value = on ? 'describe' : 'off';
  },
});

watch(
  () => props.allowExternal,
  (allowed) => {
    if (!allowed) {
      figureMode.value = 'off';
    }
  },
);

/** 张数不能留空（后端不收 null）：清空时回到默认值 */
function updateMax(value: number | null | undefined): void {
  figureMax.value = value ?? FIGURE_MAX_DEFAULT;
}
</script>

<template>
  <template v-if="allowExternal">
    <ElFormItem :label="t('kbBases.fields.figureMode')">
      <div class="kb-figure-fields__switch">
        <ElSwitch
          v-model="describing"
          name="figure_mode"
          :aria-label="t('kbBases.fields.figureMode')"
          :disabled="disabled"
        />
        <span class="kb-figure-fields__hint">{{ t('kbBases.figureHint') }}</span>
      </div>
    </ElFormItem>
    <template v-if="describing">
      <ElFormItem :label="t('kbBases.fields.figureModel')" :error="modelError">
        <ModelTargetSelect
          v-model="figureModel"
          category="llm"
          capability="vision"
          :placeholder="modelPlaceholder"
          :aria-label="t('kbBases.fields.figureModel')"
          :disabled="disabled"
        />
      </ElFormItem>
      <ElFormItem :label="t('kbBases.fields.figureMax')">
        <ElInputNumber
          :model-value="figureMax"
          name="figure_max_per_document"
          :aria-label="t('kbBases.fields.figureMax')"
          :min="FIGURE_MAX_LOWER"
          :max="FIGURE_MAX_UPPER"
          :step="1"
          :precision="0"
          :value-on-clear="FIGURE_MAX_DEFAULT"
          :disabled="disabled"
          controls-position="right"
          @update:model-value="updateMax"
        >
          <template #suffix>{{ t('kbBases.figureUnit') }}</template>
        </ElInputNumber>
      </ElFormItem>
    </template>
  </template>
</template>

<style scoped lang="scss">
.kb-figure-fields {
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
