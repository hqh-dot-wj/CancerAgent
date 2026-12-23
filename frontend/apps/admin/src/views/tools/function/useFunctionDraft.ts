import { ElMessage } from 'element-plus';
import {
  computed,
  type ComputedRef,
  reactive,
  ref,
  type Ref,
  shallowRef,
  type ShallowRef,
} from 'vue';
import {
  analyzeFunction,
  type FunctionDraftOut,
  getFunctionDraft,
  schemaIssues,
  updateFunctionDraft,
} from '@/api/toolFunctions';
import { type LatestLoad, useLatestLoad } from '@/composables/useLatestLoad';
import { i18n } from '@/plugins/i18n';
import { showToolProblem } from '../problems';
import {
  type DraftField,
  type DraftForm,
  draftFormOf,
  draftKey,
  draftPayload,
  FUNCTION_DESCRIPTION_MAX_LENGTH,
  type FieldIssue,
  fieldIssueOf,
  formKey,
  jsonText,
  MEMORY_DEFAULT,
} from './functionForm';

/**
 * 「代码」页签的草稿（executor-v1.md 10.2、10.3）：拉取、表单、保存、从代码生成，和标在字段上的问题。
 * - 保存带草稿的 If-Match；保存期间表单又改了时不拿返回值覆盖表单，只记下新的基准；
 * - 从代码生成只把说明和参数 schema 填进表单（不保存），warnings 留着给人看，保存或再生成时清掉；
 * - 接口拒绝时 issues 按路径分到字段上，再弹出错误码的文案；改了哪个字段就清掉哪个字段的问题。
 */

type Busy = '' | 'save' | 'analyze';

export interface FunctionDraftState {
  readonly draft: Readonly<Ref<FunctionDraftOut | undefined>>;
  readonly form: DraftForm;
  readonly issues: Readonly<Ref<readonly FieldIssue[]>>;
  readonly warnings: Readonly<Ref<readonly string[]>>;
  readonly dirty: ComputedRef<boolean>;
  readonly busy: Readonly<Ref<Busy>>;
  readonly load: LatestLoad;
  reload(): Promise<void>;
  /** 保存成功返回新的草稿，失败返回 null；quiet 时不弹「已保存」 */
  save(quiet?: boolean): Promise<FunctionDraftOut | null>;
  /** 有改动时先保存；返回能拿去试运行、发布的草稿 */
  ensureSaved(): Promise<FunctionDraftOut | null>;
  analyze(): Promise<void>;
  /** 接口拒绝：issues 标到字段上，弹出文案 */
  reject(error: unknown): void;
  update(patch: Partial<DraftForm>): void;
}

interface DraftCore {
  draft: ShallowRef<FunctionDraftOut | undefined>;
  form: DraftForm;
  issues: ShallowRef<readonly FieldIssue[]>;
  warnings: ShallowRef<readonly string[]>;
  busy: Ref<Busy>;
  savedKey: Ref<string>;
}

function emptyForm(): DraftForm {
  return {
    operation: '',
    description: '',
    source: '',
    input_schema: '',
    output_schema: '',
    config_schema: '',
    allowed_domains: [],
    memory_mb: MEMORY_DEFAULT,
    side_effect: true,
  };
}

function issueActions(core: DraftCore) {
  function reject(error: unknown): void {
    core.issues.value = schemaIssues(error).map(fieldIssueOf);
    showToolProblem(error);
  }

  function clearIssues(fields: readonly string[]): void {
    const touched = new Set<string>(fields);
    const kept = core.issues.value.filter(
      (issue) => issue.field === null || !touched.has(issue.field),
    );
    if (kept.length !== core.issues.value.length) {
      core.issues.value = kept;
    }
  }

  function update(patch: Partial<DraftForm>): void {
    Object.assign(core.form, patch);
    clearIssues(Object.keys(patch));
  }

  return { reject, clearIssues, update };
}

/** submitted 是提交时表单的指纹：表单之后没再改才拿返回值覆盖 */
function accept(core: DraftCore, next: FunctionDraftOut, submitted?: string): void {
  core.draft.value = next;
  core.savedKey.value = draftKey(next);
  if (submitted === undefined || formKey(core.form) === submitted) {
    Object.assign(core.form, draftFormOf(next));
  }
}

function saveAction(core: DraftCore, reject: (error: unknown) => void) {
  return async function save(quiet = false): Promise<FunctionDraftOut | null> {
    const current = core.draft.value;
    if (!current || core.busy.value) {
      return null;
    }
    const { body, issues } = draftPayload(core.form);
    if (!body) {
      core.issues.value = issues;
      ElMessage.error(i18n.global.t('errors.FUNCTION_SCHEMA_INVALID'));
      return null;
    }
    const submitted = formKey(core.form);
    core.busy.value = 'save';
    try {
      const next = await updateFunctionDraft(current, body);
      core.issues.value = [];
      core.warnings.value = [];
      accept(core, next, submitted);
      if (!quiet) {
        ElMessage.success(i18n.global.t('tools.toast.saved'));
      }
      return next;
    } catch (error) {
      reject(error);
      return null;
    } finally {
      core.busy.value = '';
    }
  };
}

function analyzeAction(core: DraftCore, actions: ReturnType<typeof issueActions>) {
  return async function analyze(): Promise<void> {
    const current = core.draft.value;
    if (!current || core.busy.value) {
      return;
    }
    core.busy.value = 'analyze';
    try {
      const result = await analyzeFunction(current.tool_id, core.form.source);
      const fields: DraftField[] = ['input_schema', 'source'];
      core.form.input_schema = jsonText(result.input_schema);
      if (result.description) {
        core.form.description = result.description.slice(0, FUNCTION_DESCRIPTION_MAX_LENGTH);
        fields.push('description');
      }
      actions.clearIssues(fields);
      core.warnings.value = result.warnings;
    } catch (error) {
      actions.reject(error);
    } finally {
      core.busy.value = '';
    }
  };
}

export function useFunctionDraft(toolId: () => string): FunctionDraftState {
  const core: DraftCore = {
    draft: shallowRef<FunctionDraftOut>(),
    form: reactive<DraftForm>(emptyForm()),
    issues: shallowRef<readonly FieldIssue[]>([]),
    warnings: shallowRef<readonly string[]>([]),
    busy: ref<Busy>(''),
    savedKey: ref(''),
  };
  // 已经显示着草稿时再拉失败只提示；第一次拉失败由页签显示「加载失败」
  const load = useLatestLoad({ onError: (error) => core.draft.value && showToolProblem(error) });
  const dirty = computed(
    () => core.draft.value !== undefined && formKey(core.form) !== core.savedKey.value,
  );
  const actions = issueActions(core);
  const save = saveAction(core, actions.reject);

  function reload(): Promise<void> {
    const id = toolId();
    return load.run(
      (signal) => getFunctionDraft(id, signal),
      (next) => accept(core, next),
    );
  }

  return {
    draft: core.draft,
    form: core.form,
    issues: core.issues,
    warnings: core.warnings,
    dirty,
    busy: core.busy,
    load,
    reload,
    save,
    ensureSaved: async () => (dirty.value ? save(true) : (core.draft.value ?? null)),
    analyze: analyzeAction(core, actions),
    reject: actions.reject,
    update: actions.update,
  };
}
