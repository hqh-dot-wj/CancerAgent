<script setup lang="ts">
import type { components } from '@agent-platform/api-client';
import { ElButton } from 'element-plus';
import { computed, ref, watch } from 'vue';
import AnswerMarkdown from '../AnswerMarkdown.vue';
import InputFields from '../InputFields.vue';
import { collectInputs, type InputValues, syncValues } from '../inputForm';
import type { InputProblem } from '../useDebugSession';
import PendingCard from './PendingCard.vue';
import { useCountdown } from './useCountdown';

/**
 * 人工输入表单（admin-agent-v1.md 第 5.7 节）：标题；content 是服务端渲染好的模板，可能带着上游模型的输出，
 * 按 Markdown 渲染（MarkdownContent 只生成 VNode，不写 HTML）；字段的默认值已由服务端算好；
 * 按钮按 actions 的顺序和样式。HUMAN_INPUT_INVALID 能对上字段时标在字段下，否则写在表单顶部。
 */
const props = defineProps<{
  item: components['schemas']['HumanInputItem'];
  /** 表单没有标题时用节点名 */
  nodeName: string;
  /** 409 以后：已超时或在别处处理过 */
  closed: boolean;
  /** 这一项正在提交 */
  busy: boolean;
  /** 有一项正在提交：按钮都不可点 */
  locked: boolean;
  problem: InputProblem | null;
}>();

const emit = defineEmits<{
  submit: [actionId: string, values: InputValues];
  /** 改了值：清掉上次的 HUMAN_INPUT_INVALID */
  edit: [];
}>();

const countdown = useCountdown(() => props.item.deadline_at);
const fields = computed(() => props.item.form.fields ?? []);
const values = ref<InputValues>(syncValues(fields.value, {}));
const pressed = ref<string | null>(null);
const settled = computed(() => props.closed || countdown.expired);
const formProblem = computed(() => (props.problem?.field ? '' : (props.problem?.message ?? '')));

watch(fields, (next) => {
  values.value = syncValues(next, values.value);
});

function setValue(name: string, value: unknown): void {
  values.value = { ...values.value, [name]: value };
  emit('edit');
}

function submit(actionId: string): void {
  pressed.value = actionId;
  emit('submit', actionId, collectInputs(fields.value, values.value));
}
</script>

<template>
  <PendingCard
    class="human-input-card"
    :deadline="item.deadline_at"
    :countdown="countdown"
    :closed="closed"
  >
    <template #title>{{ item.form.title || nodeName }}</template>
    <AnswerMarkdown v-if="item.form.content" :text="item.form.content" />
    <p v-if="formProblem" class="human-input-card__problem" role="alert">{{ formProblem }}</p>
    <InputFields
      v-if="fields.length > 0"
      :fields="fields"
      :values="values"
      :problem="problem"
      :disabled="settled"
      @update="setValue"
    />
    <template #actions>
      <ElButton
        v-for="action in item.form.actions"
        :key="action.id"
        :type="action.style"
        :disabled="locked || countdown.expired"
        :loading="busy && pressed === action.id"
        @click="submit(action.id)"
      >
        {{ action.label }}
      </ElButton>
    </template>
  </PendingCard>
</template>

<style scoped lang="scss">
.human-input-card {
  &__problem {
    margin: 0;
    font-size: 12px;
    color: var(--el-color-danger);
  }

  :deep(.input-fields .el-form-item:last-child) {
    margin-bottom: 0;
  }
}
</style>
