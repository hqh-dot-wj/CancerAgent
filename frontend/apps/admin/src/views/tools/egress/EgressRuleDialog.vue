<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import {
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
  ElRadio,
  ElRadioGroup,
  ElSwitch,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { createEgressRule, type EgressRuleOut, updateEgressRule } from '@/api/tools';
import { newIdempotencyKey } from '../list/toolForm';
import { toolProblemText } from '../problems';
import {
  createPayload,
  DEFAULT_PORTS,
  EGRESS_SCHEMES,
  egressErrors,
  egressFormOf,
  egressReady,
  emptyEgressForm,
  HOST_MAX_LENGTH,
  NOTE_MAX_LENGTH,
  PATH_PREFIX_MAX_LENGTH,
  PORT_MAX,
  PORT_MIN,
  updatePatch,
  wildcardExamples,
} from './egressForm';

/**
 * 新建、编辑出网规则（toolhub-v1.md 12.5）：协议、主机、端口（留空按协议取默认，占位文字写默认端口）、
 * 路径前缀、备注、启用。主机写通配符时在输入框下方列出会匹配、不会匹配的主机。
 * 编辑时只提交改了的字段（带 If-Match）；重复、不合规、被别人改过的原因写在按钮旁。
 */
defineOptions({ name: 'EgressRuleDialog' });

const props = defineProps<{
  /** 编辑的规则；不传是新建 */
  rule?: EgressRuleOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [rule: EgressRuleOut];
}>();

/** 字段下显示的错误码；其余写在按钮旁 */
const HOST_CODES: ReadonlySet<string> = new Set(['EGRESS_RULE_INVALID', 'EGRESS_RULE_DUPLICATE']);

const { t } = useI18n();
const form = ref(emptyEgressForm());
const errors = reactive({ host: '', note: '' });
const saving = ref(false);
const submitError = ref('');
let idempotencyKey = '';

/** 通配符会匹配、不会匹配的主机，按顿号连起来 */
const examples = computed(() => {
  const found = wildcardExamples(form.value.host);
  return found && { matches: found.matches.join('、'), misses: found.misses.join('、') };
});
const patch = computed(() => (props.rule ? updatePatch(form.value, props.rule) : undefined));
const canSave = computed(
  () => egressReady(form.value) && (!patch.value || Object.keys(patch.value).length > 0),
);

watch(
  visible,
  (open) => {
    if (!open) {
      return;
    }
    form.value = props.rule ? egressFormOf(props.rule) : emptyEgressForm();
    Object.assign(errors, { host: '', note: '' });
    submitError.value = '';
    idempotencyKey = newIdempotencyKey();
  },
  { immediate: true },
);

watch(
  () => JSON.stringify(form.value),
  () => {
    Object.assign(errors, { host: '', note: '' });
    submitError.value = '';
  },
);

function request(): Promise<EgressRuleOut> {
  if (props.rule && patch.value) {
    return updateEgressRule(props.rule, patch.value);
  }
  return createEgressRule(createPayload(form.value), idempotencyKey);
}

async function save(): Promise<void> {
  Object.assign(errors, egressErrors(form.value));
  if (!canSave.value || saving.value || errors.host || errors.note) {
    return;
  }
  saving.value = true;
  try {
    const saved = await request();
    ElMessage.success(t(props.rule ? 'tools.egress.toast.saved' : 'tools.egress.toast.created'));
    visible.value = false;
    emit('saved', saved);
  } catch (error) {
    const text = toolProblemText(error);
    if (HOST_CODES.has(problemCode(error) ?? '')) {
      errors.host = text;
    } else {
      submitError.value = text;
    }
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t(rule ? 'tools.egress.form.editTitle' : 'tools.egress.form.createTitle')"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm class="egress-dialog" label-position="top" @submit.prevent="save">
      <ElFormItem :label="t('tools.egress.form.scheme')" required>
        <ElRadioGroup v-model="form.scheme" name="scheme">
          <ElRadio v-for="scheme in EGRESS_SCHEMES" :key="scheme" :value="scheme">
            {{ scheme }}
          </ElRadio>
        </ElRadioGroup>
      </ElFormItem>
      <ElFormItem :label="t('tools.egress.form.host')" :error="errors.host" required>
        <ElInput
          v-model="form.host"
          name="host"
          autocomplete="off"
          :placeholder="t('tools.egress.form.hostPlaceholder')"
          :maxlength="HOST_MAX_LENGTH"
        />
        <div v-if="examples" class="egress-dialog__examples">
          <span>{{ t('tools.egress.form.wildcardMatches', { hosts: examples.matches }) }}</span>
          <span>{{ t('tools.egress.form.wildcardMisses', { hosts: examples.misses }) }}</span>
        </div>
      </ElFormItem>
      <div class="egress-dialog__row">
        <ElFormItem :label="t('tools.egress.form.port')">
          <ElInputNumber
            v-model="form.port"
            name="port"
            :aria-label="t('tools.egress.form.port')"
            :min="PORT_MIN"
            :max="PORT_MAX"
            step-strictly
            :controls="false"
            :value-on-clear="null"
            :placeholder="String(DEFAULT_PORTS[form.scheme])"
          />
        </ElFormItem>
        <ElFormItem class="egress-dialog__path" :label="t('tools.egress.form.pathPrefix')">
          <ElInput
            v-model="form.pathPrefix"
            name="path_prefix"
            autocomplete="off"
            :maxlength="PATH_PREFIX_MAX_LENGTH"
          />
        </ElFormItem>
      </div>
      <ElFormItem :label="t('tools.egress.form.note')" :error="errors.note">
        <ElInput v-model="form.note" name="note" :maxlength="NOTE_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('tools.egress.form.enabled')">
        <ElSwitch v-model="form.enabled" name="enabled" />
      </ElFormItem>
    </ElForm>
    <template #footer>
      <div class="egress-dialog__footer">
        <span v-if="submitError" class="egress-dialog__error" role="alert">{{ submitError }}</span>
        <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
        <ElButton type="primary" :loading="saving" :disabled="!canSave" @click="save">
          {{ t('tools.egress.form.save') }}
        </ElButton>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.egress-dialog {
  &__examples {
    display: flex;
    flex-direction: column;
    margin-top: 4px;
    font-size: 12px;
    line-height: 1.6;
    color: var(--ap-text-secondary);
  }

  &__row {
    display: flex;
    gap: 16px;
  }

  &__path {
    flex: 1;
  }

  &__footer {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
  }

  &__error {
    flex: 1;
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-danger);
    text-align: left;
  }
}
</style>
