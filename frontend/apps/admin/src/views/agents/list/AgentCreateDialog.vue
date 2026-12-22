<script setup lang="ts">
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElRadioButton,
  ElRadioGroup,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AgentOut, createAgent } from '@/api/agents';
import { problemMessage } from '@/api/problem';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import {
  AGENT_DESCRIPTION_MAX_LENGTH,
  AGENT_KINDS,
  AGENT_NAME_MAX_LENGTH,
  agentTextErrors,
  createPayload,
  emptyCreateForm,
  hasTextErrors,
  kindKey,
  newIdempotencyKey,
  noTextErrors,
} from './agentForm';

/**
 * 新建智能体（要 agent.create）：名称、类型、描述。成功后交给父组件（跳到详情页的编排页签）。
 * Idempotency-Key 在弹窗打开时生成一次，失败后重试、重复点击都用同一个：
 * 第一次其实建成了、只是响应没回来时，后端回放第一次的结果，不会建出两个。
 */
defineOptions({ name: 'AgentCreateDialog' });

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  created: [agent: AgentOut];
}>();

const { t } = useI18n();
const form = reactive(emptyCreateForm());
const errors = reactive(noTextErrors());
const formError = ref('');
const submitting = ref(false);
let idempotencyKey = '';

const filled = computed(() => form.name.trim() !== '');

watch(
  visible,
  (open) => {
    if (open) {
      idempotencyKey = newIdempotencyKey();
    }
  },
  { immediate: true },
);

function validate(): boolean {
  Object.assign(errors, agentTextErrors(form));
  return !hasTextErrors(errors);
}

async function submit(): Promise<void> {
  if (!filled.value || submitting.value || !validate()) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    const created = await createAgent(createPayload(form), idempotencyKey);
    visible.value = false;
    emit('created', created);
  } catch (failure) {
    formError.value = problemMessage(failure);
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  Object.assign(form, emptyCreateForm());
  Object.assign(errors, noTextErrors());
  formError.value = '';
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('agents.create')"
    width="520px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('agents.fields.name')" :error="errors.name" required>
        <ElInput
          v-model="form.name"
          name="name"
          autocomplete="off"
          :maxlength="AGENT_NAME_MAX_LENGTH"
          @input="errors.name = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('agents.fields.kind')" required>
        <div class="agent-create__kind">
          <ElRadioGroup v-model="form.kind" name="kind">
            <ElRadioButton v-for="kind in AGENT_KINDS" :key="kind" :value="kind">
              {{ t(kindKey(kind)) }}
            </ElRadioButton>
          </ElRadioGroup>
          <span class="agent-create__hint">{{ t('agents.kindLocked') }}</span>
        </div>
      </ElFormItem>
      <ElFormItem :label="t('agents.fields.description')" :error="errors.description">
        <ElInput
          v-model="form.description"
          name="description"
          type="textarea"
          :rows="3"
          :maxlength="AGENT_DESCRIPTION_MAX_LENGTH"
          @input="errors.description = ''"
        />
      </ElFormItem>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!filled" @click="submit">
        {{ t('agents.create') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.agent-create {
  &__kind {
    display: flex;
    gap: 12px;
    align-items: center;
  }

  &__hint {
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
  }
}
</style>
