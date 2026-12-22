<script setup lang="ts">
import { ElButton, ElForm, ElFormItem, ElInput, ElMessage, ElSwitch } from 'element-plus';
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { updateKnowledgeBase } from '@/api/knowledge';
import { problemMessage, showProblem } from '@/api/problem';
import ModelTargetSelect from '@/components/model/ModelTargetSelect.vue';
import KbFigureFields from '../bases/KbFigureFields.vue';
import KbParseFields from '../bases/KbParseFields.vue';
import {
  isFigureModelProblem,
  KB_DESCRIPTION_MAX_LENGTH,
  KB_NAME_MAX_LENGTH,
  kbTextErrors,
} from '../bases/kbForm';
import { useDefaultModelPlaceholder } from '../modelDefaults';
import { kbAllows, type KnowledgeTabProps } from '../tabs';
import NumberFields from './NumberFields.vue';
import { CHUNK_FIELDS, chunkRange, RETRIEVAL_FIELDS } from './numberFields';
import SettingsReindexActions from './SettingsReindexActions.vue';
import {
  rewriteModelMissing,
  settingsComplete,
  settingsFormOf,
  settingsPatch,
} from './settingsForm';

/**
 * 设置页签（要 edit）：基本、解析（含图片理解）、检索三组。「保存」只提交改过的字段（PATCH）；
 * 开了查询改写却没选改写模型时拦下，错误挂在改写模型下面。保存按钮旁一直有「全部重建」
 * 「全部重新解析」（SettingsReindexActions）。有没保存的改动时，别的页签刷新了知识库也不覆盖表单。
 * 删除中时只读。
 */
defineOptions({ name: 'KnowledgeSettingsTab' });

const props = defineProps<KnowledgeTabProps>();

const emit = defineEmits<{ changed: [] }>();

function noErrors() {
  return { name: '', description: '', figureModel: '', queryModel: '' };
}

const { t } = useI18n();
/** 表单是对着它改的；保存成功或没有改动时跟着最新的知识库走 */
const baseline = shallowRef(props.kb);
const form = ref(settingsFormOf(props.kb));
const errors = reactive(noErrors());
const saving = ref(false);
const rerankPlaceholder = useDefaultModelPlaceholder('rerank');

const editable = computed(() => kbAllows(props.kb, 'edit'));
const patch = computed(() => settingsPatch(form.value, baseline.value));
const dirty = computed(() => Object.keys(patch.value).length > 0);
const canSave = computed(() => editable.value && dirty.value && settingsComplete(form.value));

function resetTo(kb: KnowledgeTabProps['kb']): void {
  baseline.value = kb;
  form.value = settingsFormOf(kb);
  Object.assign(errors, noErrors());
}

/** 视觉模型不合格挂在视觉模型下面，其余错误用消息提示 */
function showFailure(failure: unknown): void {
  if (isFigureModelProblem(failure)) {
    errors.figureModel = problemMessage(failure);
    return;
  }
  showProblem(failure);
}

watch(
  () => props.kb,
  (kb) => {
    if (!dirty.value) {
      resetTo(kb);
    }
  },
);

watch(
  () => [form.value.rewrite_query, form.value.query_model_or_route],
  () => {
    errors.queryModel = '';
  },
);

function validate(): boolean {
  Object.assign(errors, kbTextErrors(form.value.name, form.value.description));
  errors.queryModel = rewriteModelMissing(form.value)
    ? t('kbBases.settings.queryModelRequired')
    : '';
  return errors.name === '' && errors.description === '' && errors.queryModel === '';
}

async function save(): Promise<void> {
  if (!canSave.value || saving.value || !validate()) {
    return;
  }
  const body = patch.value;
  saving.value = true;
  errors.figureModel = '';
  try {
    resetTo(await updateKnowledgeBase(props.kb.id, body));
    ElMessage.success(t('kbBases.settings.saved'));
    emit('changed');
  } catch (error) {
    showFailure(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <!-- novalidate：分块大小的 min 随别的项变化，和 step 对不齐时浏览器会拦下提交；范围已由控件钳制 -->
  <ElForm
    class="kb-settings"
    label-position="top"
    novalidate
    :disabled="!editable"
    @submit.prevent="save"
  >
    <section class="kb-settings__group">
      <h3 class="kb-settings__title">{{ t('kbBases.settings.groups.basic') }}</h3>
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
      <ElFormItem :label="t('kbBases.fields.accessControlled')">
        <div class="kb-settings__switch">
          <ElSwitch
            v-model="form.access_controlled"
            name="access_controlled"
            :aria-label="t('kbBases.fields.accessControlled')"
          />
          <span class="kb-settings__hint">{{ t('kbBases.accessControlledHint') }}</span>
        </div>
      </ElFormItem>
    </section>
    <section class="kb-settings__group">
      <h3 class="kb-settings__title">{{ t('kbBases.settings.groups.parse') }}</h3>
      <KbParseFields
        v-model:parse-mode="form.parse_mode"
        v-model:allow-external="form.allow_external_parse"
        v-model:ocr-model="form.ocr_model_or_route"
        :disabled="!editable"
      />
      <KbFigureFields
        v-model:figure-mode="form.figure_mode"
        v-model:figure-model="form.figure_model_or_route"
        v-model:figure-max="form.figure_max_per_document"
        :allow-external="form.allow_external_parse"
        :model-error="errors.figureModel"
        :disabled="!editable"
        @update:figure-model="errors.figureModel = ''"
      />
    </section>
    <section class="kb-settings__group">
      <h3 class="kb-settings__title">{{ t('kbBases.settings.groups.retrieval') }}</h3>
      <ElFormItem :label="t('kbBases.fields.rerankModel')">
        <ModelTargetSelect
          v-model="form.rerank_model_or_route"
          category="rerank"
          :placeholder="rerankPlaceholder"
          :aria-label="t('kbBases.fields.rerankModel')"
        />
      </ElFormItem>
      <ElFormItem :label="t('kbBases.fields.rewriteQuery')">
        <div class="kb-settings__switch">
          <ElSwitch
            v-model="form.rewrite_query"
            name="rewrite_query"
            :aria-label="t('kbBases.fields.rewriteQuery')"
          />
          <span class="kb-settings__hint">{{ t('kbBases.rewriteHint') }}</span>
        </div>
      </ElFormItem>
      <ElFormItem :label="t('kbBases.fields.queryModel')" :error="errors.queryModel">
        <ModelTargetSelect
          v-model="form.query_model_or_route"
          category="llm"
          :placeholder="t('kbBases.queryModelUnset')"
          :aria-label="t('kbBases.fields.queryModel')"
        />
      </ElFormItem>
      <NumberFields
        v-model="form.retrieval_defaults"
        :fields="RETRIEVAL_FIELDS"
        label-prefix="kbBases.settings.retrieval"
        :disabled="!editable"
      />
      <NumberFields
        v-model="form.chunk_policy"
        :fields="CHUNK_FIELDS"
        label-prefix="kbBases.settings.chunk"
        :range="chunkRange"
        :disabled="!editable"
      />
    </section>
    <div v-if="editable" class="kb-settings__actions">
      <ElButton type="primary" native-type="submit" :loading="saving" :disabled="!canSave">
        {{ t('kbBases.settings.save') }}
      </ElButton>
      <SettingsReindexActions :kb="kb" @queued="emit('changed')" />
    </div>
  </ElForm>
</template>

<style scoped lang="scss">
.kb-settings {
  max-width: 760px;

  &__group + &__group {
    margin-top: 8px;
  }

  &__title {
    margin: 0 0 12px;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
    color: var(--ap-text-primary);
  }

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

  &__actions {
    display: flex;
    gap: 8px;
    align-items: center;
  }
}
</style>
