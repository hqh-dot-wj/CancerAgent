<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElSwitch,
  vLoading,
} from 'element-plus';
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage, showProblem } from '@/api/problem';
import { schemaIssues } from '@/api/toolFunctions';
import {
  createToolBinding,
  listToolOperations,
  type ToolBindingOut,
  type ToolOperationOut,
  type ToolUsableItem,
  updateToolBinding,
} from '@/api/toolBindings';
import EmptyState from '@/components/common/EmptyState.vue';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { newIdempotencyKey } from '@/views/agents/list/agentForm';
import ConfigFields from '@/views/tools/function/ConfigFields.vue';
import {
  type ConfigEdit,
  configErrors,
  configIssueErrors,
  withConfigEdit,
} from '@/views/tools/function/configForm';
import BindingCredentialFields from './BindingCredentialFields.vue';
import {
  aliasValid,
  BINDING_ALIAS_MAX_LENGTH,
  bindingConfigItems,
  bindingFormOf,
  bindingFormReady,
  createPayload,
  credentialShape,
  emptyBindingForm,
  emptyCredential,
  isSkill,
  maskAlias,
  operationRows,
  scriptRows,
  updatePayload,
} from './bindingForm';
import { type BindingKind, KIND_TEXTS } from './bindingKinds';
import BindingOperations from './BindingOperations.vue';
import BindingScripts from './BindingScripts.vue';
import BindingToolSelect from './BindingToolSelect.vue';

/**
 * 「添加工具」「编辑工具」（admin-agent-v1.md 第 4.4 节「工具绑定」，toolhub-v1.md 第 7、9.2 节）：
 * 先选工具，再勾启用的操作（GET /tools/{id}/operations）；别名可选，保存后不能改；「需要确认」只管没有副作用的操作；
 * 工具设成每个绑定自带凭据时按认证方式填凭据，编辑时显示脱敏提示，点「更换凭据」才填新的。
 * 每个绑定自带配置的函数工具、技能（executor-v1.md 10.4）在编辑时按 config_schema 填配置和密钥（密钥只写，
 * 显示提示，缺的必填项标「未填写」）；新建时还拿不到 config_schema，建好后有缺的必填项就留在弹窗里转成编辑，
 * 接着填。
 * 技能（store-v1.md 12.2）整体绑定：不选操作，只读列出它的脚本，没有脚本的也能绑。
 * 操作、脚本没取到时原处写原因、可以重试，新建的取到以前不能保存。保存途中不能关。
 * 新建的 Idempotency-Key 在打开时生成一次；别名重复挂到别名下，其余错误（含 409 TOOL_BINDING_IN_USE）
 * 按错误码文案显示在表单底部；配置不合规（400 FUNCTION_CONFIG_INVALID）时 issues 另外标到对应的配置项上。
 */
defineOptions({ name: 'BindingDialog' });

/** 请求体里配置所在的路径，接口 issues 的 path 以它开头 */
const CONFIG_OVERRIDE_PATH = '/config_override';

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  agentId: string;
  /** 编辑的绑定；添加时为 null */
  binding: ToolBindingOut | null;
  /** 只列、只添加哪一类（工具或技能），标题跟着变；不给时都列 */
  kind?: BindingKind;
}>();

const emit = defineEmits<{ saved: [binding: ToolBindingOut] }>();

const { t } = useI18n();
const form = reactive(emptyBindingForm());
const bindable = shallowRef<readonly ToolOperationOut[]>([]);
const operationsLoad = useLatestLoad({ onError: reportStale });
const aliasError = ref('');
const formError = ref('');
const configIssues = ref<Record<string, string>>({});
const submitting = ref(false);
/** 这次新建出来、还要接着填配置的绑定 */
const created = shallowRef<ToolBindingOut | null>(null);
let idempotencyKey = '';

const current = computed(() => created.value ?? props.binding);
const editing = computed(() => current.value !== null);
const skill = computed(() => isSkill(form.tool));
const shape = computed(() => credentialShape(form.tool));
const configItems = computed(() => bindingConfigItems(current.value));
const rows = computed(() => operationRows(bindable.value, current.value?.operations));
const scripts = computed(() => scriptRows(bindable.value, current.value?.operations));
/** 没取到，也没有绑定上已启用的可以显示 */
const unlisted = computed(() => operationsLoad.failed && rows.value.length === 0);
const ready = computed(
  () =>
    bindingFormReady(form, editing.value) &&
    (editing.value || !(operationsLoad.loading || operationsLoad.failed)),
);
const credentialShown = computed(() => !editing.value || form.replaceCredential);
const texts = computed(() => KIND_TEXTS[props.kind ?? 'tool']);
const title = computed(() => t(editing.value ? texts.value.editTitle : texts.value.addTitle));

watch(
  visible,
  (open) => {
    if (open) {
      start();
    }
  },
  { immediate: true },
);

/** 编辑时照样列出已启用的，另外弹一次提示；什么都没有时原因写在列表的位置 */
function reportStale(error: unknown): void {
  if (rows.value.length > 0) {
    showProblem(error);
  }
}

function loadOperations(toolId: string): void {
  void operationsLoad.run(
    (signal) => listToolOperations(toolId, signal),
    (operations) => {
      bindable.value = operations;
    },
  );
}

function start(): void {
  idempotencyKey = newIdempotencyKey();
  created.value = null;
  configIssues.value = {};
  Object.assign(form, props.binding ? bindingFormOf(props.binding) : emptyBindingForm());
  bindable.value = [];
  if (form.tool) {
    loadOperations(form.tool.id);
  }
}

function pickTool(tool: ToolUsableItem | null): void {
  Object.assign(form, { tool, operations: [], credential: emptyCredential() });
  bindable.value = [];
  if (tool) {
    loadOperations(tool.id);
  }
}

function setAlias(value: string): void {
  form.alias = maskAlias(value);
  aliasError.value = '';
}

function save(): Promise<ToolBindingOut> {
  const binding = current.value;
  return binding
    ? updateToolBinding(props.agentId, binding, updatePayload(form, configItems.value))
    : createToolBinding(props.agentId, createPayload(form), idempotencyKey);
}

/** 刚建好、还缺必填配置的绑定（函数工具、技能）：留在弹窗里转成编辑 */
function keepEditing(saved: ToolBindingOut): boolean {
  if (current.value !== null || (saved.function_config?.missing.length ?? 0) === 0) {
    return false;
  }
  created.value = saved;
  Object.assign(form, bindingFormOf(saved));
  return true;
}

function editConfig(change: ConfigEdit): void {
  form.config = withConfigEdit(form.config, change);
  if (configIssues.value[change.name]) {
    configIssues.value = { ...configIssues.value, [change.name]: '' };
  }
}

async function submit(): Promise<void> {
  if (!ready.value || submitting.value) {
    return;
  }
  if (!aliasValid(form.alias)) {
    aliasError.value = t('agentTools.dialog.aliasInvalid');
    return;
  }
  configIssues.value = configErrors(configItems.value, form.config);
  if (Object.keys(configIssues.value).length > 0) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    const saved = await save();
    if (!keepEditing(saved)) {
      visible.value = false;
    }
    emit('saved', saved);
  } catch (failure) {
    if (problemCode(failure) === 'BINDING_ALIAS_DUPLICATE') {
      aliasError.value = problemMessage(failure);
    } else {
      configIssues.value = configIssueErrors(schemaIssues(failure), CONFIG_OVERRIDE_PATH).byName;
      formError.value = problemMessage(failure);
    }
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  Object.assign(form, emptyBindingForm());
  bindable.value = [];
  aliasError.value = '';
  formError.value = '';
  configIssues.value = {};
  created.value = null;
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="title"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t(texts.name)" required>
        <span v-if="editing" class="binding-dialog__tool">{{ form.tool?.name }}</span>
        <BindingToolSelect v-else :tool-id="form.tool?.id ?? ''" :kind="kind" @pick="pickTool" />
      </ElFormItem>
      <ElFormItem
        v-if="form.tool"
        :label="t(skill ? 'agentTools.dialog.scripts' : 'agentTools.dialog.operations')"
        :required="!skill"
      >
        <div v-loading="operationsLoad.loading" class="binding-dialog__operations">
          <EmptyState v-if="unlisted" :text="problemMessage(operationsLoad.error)">
            <ElButton link type="primary" @click="loadOperations(form.tool.id)">
              {{ t('common.retry') }}
            </ElButton>
          </EmptyState>
          <BindingScripts
            v-else-if="skill"
            :rows="scripts"
            :require-confirmation="form.requireConfirmation"
          />
          <BindingOperations
            v-else
            v-model="form.operations"
            :rows="rows"
            :require-confirmation="form.requireConfirmation"
          />
        </div>
      </ElFormItem>
      <ElFormItem :label="t('agentTools.dialog.alias')" :error="aliasError">
        <ElInput
          :model-value="form.alias"
          name="alias"
          autocomplete="off"
          :disabled="editing"
          :maxlength="BINDING_ALIAS_MAX_LENGTH"
          @update:model-value="setAlias"
        />
      </ElFormItem>
      <ElFormItem :label="t('agentTools.dialog.requireConfirmation')">
        <ElSwitch
          v-model="form.requireConfirmation"
          :aria-label="t('agentTools.dialog.requireConfirmation')"
        />
      </ElFormItem>
      <template v-if="shape">
        <ElFormItem v-if="!credentialShown" :label="t('agentTools.dialog.credential')">
          <div class="binding-dialog__credential">
            <span class="binding-dialog__hint">{{ current?.credential.hint ?? '' }}</span>
            <ElButton link type="primary" @click="form.replaceCredential = true">
              {{ t('agentTools.dialog.replaceCredential') }}
            </ElButton>
          </div>
        </ElFormItem>
        <BindingCredentialFields v-else v-model="form.credential" :shape="shape" />
      </template>
      <template v-if="configItems.length > 0">
        <h4 class="binding-dialog__section">{{ t('agentTools.dialog.config') }}</h4>
        <ConfigFields
          :draft="form.config"
          :items="configItems"
          :hints="current?.function_config?.secret_hints"
          :missing="current?.function_config?.missing"
          :errors="configIssues"
          @edit="editConfig"
        />
      </template>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
        {{ t('agentTools.dialog.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.binding-dialog {
  &__tool {
    color: var(--ap-text-primary);
  }

  &__section {
    margin: 0 0 8px;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__operations {
    width: 100%;
    min-height: 32px;
  }

  &__credential {
    display: flex;
    gap: 12px;
    align-items: center;
  }

  &__hint {
    font-family: var(--el-font-family-mono, monospace);
    color: var(--ap-text-secondary);
  }
}
</style>
