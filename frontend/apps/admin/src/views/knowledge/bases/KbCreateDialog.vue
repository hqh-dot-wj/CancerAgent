<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput } from 'element-plus';
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { createKnowledgeBase, type KnowledgeBaseOut } from '@/api/knowledge';
import { problemMessage } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import ModelTargetSelect from '@/components/model/ModelTargetSelect.vue';
import SpaceSelect from '@/components/model/SpaceSelect.vue';
import { useDefaultModelPlaceholder } from '../modelDefaults';
import KbFigureFields from './KbFigureFields.vue';
import KbParseFields from './KbParseFields.vue';
import {
  createPayload,
  emptyCreateForm,
  isFigureModelProblem,
  KB_DESCRIPTION_MAX_LENGTH,
  KB_NAME_MAX_LENGTH,
  kbTextErrors,
} from './kbForm';

const SPACE_NOT_FOUND = 'EMBEDDING_SPACE_NOT_FOUND';

/** 新建知识库：成功后交给父组件（跳到详情页）。要 knowledge.create 和 model.read（选向量空间） */
defineOptions({ name: 'KbCreateDialog' });

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [kb: KnowledgeBaseOut];
}>();

function noErrors() {
  return { name: '', description: '', space: '', figureModel: '' };
}

const { t } = useI18n();
const form = reactive(emptyCreateForm());
const errors = reactive(noErrors());
const formError = ref('');
const submitting = ref(false);
const rerankPlaceholder = useDefaultModelPlaceholder('rerank');

const filled = computed(() => form.name.trim() !== '' && form.spaceId !== null);

function validate(): boolean {
  Object.assign(errors, kbTextErrors(form.name, form.description));
  return errors.name === '' && errors.description === '';
}

/** 空间不存在挂在空间下面，视觉模型不合格挂在视觉模型下面，其余错误放表单底部 */
function showFailure(failure: unknown): void {
  if (problemCode(failure) === SPACE_NOT_FOUND) {
    errors.space = problemMessage(failure);
    return;
  }
  if (isFigureModelProblem(failure)) {
    errors.figureModel = problemMessage(failure);
    return;
  }
  formError.value = problemMessage(failure);
}

async function submit(): Promise<void> {
  if (!filled.value || submitting.value || !validate()) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  errors.figureModel = '';
  try {
    const created = await createKnowledgeBase(createPayload(form));
    visible.value = false;
    emit('created', created);
  } catch (failure) {
    showFailure(failure);
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  Object.assign(form, emptyCreateForm());
  Object.assign(errors, noErrors());
  formError.value = '';
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbBases.create')"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbBases.fields.name')" :error="errors.name" required>
        <ElInput
          v-model="form.name"
          name="name"
          autocomplete="off"
          :maxlength="KB_NAME_MAX_LENGTH"
          @input="errors.name = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('kbBases.fields.description')" :error="errors.description">
        <ElInput
          v-model="form.description"
          name="description"
          type="textarea"
          :rows="2"
          :maxlength="KB_DESCRIPTION_MAX_LENGTH"
          @input="errors.description = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('kbBases.fields.space')" :error="errors.space" required>
        <SpaceSelect
          v-model="form.spaceId"
          :aria-label="t('kbBases.fields.space')"
          @update:model-value="errors.space = ''"
        />
      </ElFormItem>
      <KbParseFields
        v-model:parse-mode="form.parseMode"
        v-model:allow-external="form.allowExternalParse"
        v-model:ocr-model="form.ocrModel"
      />
      <KbFigureFields
        v-model:figure-mode="form.figureMode"
        v-model:figure-model="form.figureModel"
        v-model:figure-max="form.figureMax"
        :allow-external="form.allowExternalParse"
        :model-error="errors.figureModel"
        @update:figure-model="errors.figureModel = ''"
      />
      <ElFormItem :label="t('kbBases.fields.rerankModel')">
        <ModelTargetSelect
          v-model="form.rerankModel"
          category="rerank"
          :placeholder="rerankPlaceholder"
          :aria-label="t('kbBases.fields.rerankModel')"
        />
      </ElFormItem>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!filled" @click="submit">
        {{ t('kbBases.create') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
