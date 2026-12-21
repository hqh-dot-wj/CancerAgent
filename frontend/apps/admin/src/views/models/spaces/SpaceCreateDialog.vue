<script setup lang="ts">
import {
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
  ElOption,
  ElRadioButton,
  ElRadioGroup,
  ElSelect,
} from 'element-plus';
import { computed, reactive, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { createEmbeddingSpace, type EmbeddingSpaceOut, type ModelOut } from '@/api/modelHub';
import { confirmThenRun } from '@/components/common/confirm';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import {
  clampDims,
  DEFAULT_DIMS,
  dimsMax,
  DIMS_MIN,
  embeddingModels,
  NAME_MAX_LENGTH,
  spaceCreateInput,
  type SpaceForm,
  spaceFormOf,
  spaceFormReady,
  VECTOR_TYPES,
  VERSION_MAX_LENGTH,
} from './spaceForm';

defineOptions({ name: 'SpaceCreateDialog' });

/**
 * 新建向量空间：模型只列向量类别；维度可留空（用占位里的默认值）。
 * 空间创建后不能修改，提交前在确认框里写明。
 */
const props = defineProps<{
  models: readonly ModelOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [space: EmbeddingSpaceOut];
}>();

const { t } = useI18n();
const form = reactive<SpaceForm>(spaceFormOf());

const choices = computed(() => embeddingModels(props.models));
const maxDims = computed(() => dimsMax(form.vectorType));
const canSubmit = computed(() => spaceFormReady(form));

watch(
  visible,
  (open) => {
    if (open) {
      Object.assign(form, spaceFormOf());
    }
  },
  { immediate: true },
);

watch(
  () => form.vectorType,
  (vectorType) => {
    form.dims = clampDims(form.dims, vectorType);
  },
);

async function create(): Promise<void> {
  const space = await createEmbeddingSpace(spaceCreateInput(form));
  ElMessage.success(t('models.created'));
  visible.value = false;
  emit('created', space);
}

function submit(): Promise<void> | undefined {
  if (!canSubmit.value) {
    return undefined;
  }
  const options = {
    title: t('models.spaces.confirmTitle'),
    message: t('models.spaces.confirmMessage'),
    confirmText: t('models.spaces.form.submit'),
  };
  return confirmThenRun(options, create);
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('models.spaces.form.title')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="space-form" label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('models.spaces.form.name')" required>
        <ElInput v-model="form.name" name="name" :maxlength="NAME_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('models.spaces.form.model')" required>
        <ElSelect
          v-model="form.modelId"
          class="space-form__model"
          placeholder=""
          :aria-label="t('models.spaces.form.model')"
          filterable
        >
          <ElOption
            v-for="model in choices"
            :key="model.id"
            :value="model.id"
            :label="`${model.display_name} · ${model.model_name}`"
          />
        </ElSelect>
      </ElFormItem>
      <div class="space-form__row">
        <ElFormItem :label="t('models.spaces.form.type')">
          <ElRadioGroup v-model="form.vectorType" class="space-form__type">
            <ElRadioButton v-for="value in VECTOR_TYPES" :key="value" :value="value">
              {{ value }}
            </ElRadioButton>
          </ElRadioGroup>
        </ElFormItem>
        <ElFormItem :label="t('models.spaces.form.dims')">
          <ElInputNumber
            v-model="form.dims"
            name="dims"
            :min="DIMS_MIN"
            :max="maxDims"
            :precision="0"
            :value-on-clear="null"
            :placeholder="String(DEFAULT_DIMS)"
            controls-position="right"
          />
        </ElFormItem>
      </div>
      <ElFormItem :label="t('models.spaces.form.version')" required>
        <ElInput v-model="form.modelVersion" name="model_version" :maxlength="VERSION_MAX_LENGTH" />
      </ElFormItem>
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :disabled="!canSubmit" @click="submit">
        {{ t('models.spaces.form.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.space-form {
  padding-top: 4px;

  &__row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 12px;
  }
}
</style>
