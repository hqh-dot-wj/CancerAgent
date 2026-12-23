<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage, vLoading } from 'element-plus';
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { installPackage } from '@/api/packages';
import type { StorePackageOut, StoreVersionOut } from '@/api/store';
import type { ToolOut } from '@/api/tools';
import EmptyState from '@/components/common/EmptyState.vue';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { nameIssueText } from '@/components/iam/names';
import { newIdempotencyKey, TOOL_NAME_MAX_LENGTH } from '../list/toolForm';
import InstallBlocks from '../package/InstallBlocks.vue';
import PackageProblem from '../package/PackageProblem.vue';
import PermissionSummary from '../package/PermissionSummary.vue';
import VersionSelect from '../package/VersionSelect.vue';
import { toolProblemText } from '../problems';
import { useStoreVersion } from './useStoreVersion';

/**
 * 安装（store-v1.md 7.2、12.1）：选版本、填名称，看过权限摘要再装。装不了的版本逐条列出原因，不能提交；
 * 没取到时写原因、能重试。提交时带上看过的权限摘要值，提交途中不能关。
 * 名称重复挂在名称下；其余的错误写在表单底部，包不合规时列出问题。没装成多半是这期间有变化（目录变了、别人
 * 先装了）：留着原因重新取这个版本，请人再确认一遍，同时 emit failed，由页面重新取包。
 * 装好是停用的，emit installed 后由页面跳到工具详情去填配置、启用。Idempotency-Key 在打开时生成一次，重试、
 * 重复点击都用同一个。
 */
defineOptions({ name: 'StoreInstallDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  pkg: StorePackageOut;
  /** 先选中的版本；它不能装（撤回、吊销）时选最新的 */
  version: string;
}>();

const emit = defineEmits<{
  installed: [tool: ToolOut];
  failed: [];
}>();

const NAME_DUPLICATE = 'TOOL_NAME_DUPLICATE';

const { t } = useI18n();
const form = reactive({ version: '', name: '' });
const nameError = ref('');
const submitError = shallowRef<unknown>();
const submitting = ref(false);
let idempotencyKey = '';

const options = computed(() => props.pkg.versions.filter((item) => item.status === 'published'));
// 打开以后才取
const chosen = useStoreVersion(
  () => props.pkg.id,
  () => (visible.value ? form.version : ''),
);
const detail = computed(() => chosen.detail.value);
/** 能装：一个包只装一份，别人先装了的，更高的版本没有「装不了的原因」，也不能再装 */
const installable = computed(
  () => props.pkg.installed === null && detail.value?.blocks.length === 0,
);
const ready = computed(() => installable.value && form.name.trim() !== '');

/** 包里没有代码的（只有说明的技能）、不能访问网络的，风险不一样 */
const riskKey = computed(() => {
  const permissions = detail.value?.permissions;
  if (!permissions) {
    return '';
  }
  if (permissions.actions.length === 0) {
    return 'toolStore.dialog.risks.instructions';
  }
  return permissions.network.length > 0
    ? 'toolStore.dialog.risks.network'
    : 'toolStore.dialog.risks.offline';
});

function clearErrors(): void {
  nameError.value = '';
  submitError.value = undefined;
}

function start(): void {
  const { latest_version: latest, display_name: name } = props.pkg;
  const wanted = [props.version, latest].find((value) =>
    options.value.some((item) => item.version === value),
  );
  idempotencyKey = newIdempotencyKey();
  form.version = wanted ?? options.value[0]?.version ?? '';
  form.name = name.slice(0, TOOL_NAME_MAX_LENGTH);
  clearErrors();
}

watch(
  visible,
  (open) => {
    if (open) {
      start();
    }
  },
  { immediate: true },
);
watch(() => form.version, clearErrors);

function onError(error: unknown): void {
  if (problemCode(error) === NAME_DUPLICATE) {
    nameError.value = toolProblemText(error);
    return;
  }
  submitError.value = error;
  void chosen.reload();
  emit('failed');
}

function install(confirmed: StoreVersionOut): Promise<ToolOut> {
  const body = {
    package_id: props.pkg.id,
    version: confirmed.version,
    permissions_sha256: confirmed.permissions_sha256,
    name: form.name.trim(),
  };
  return installPackage(body, idempotencyKey);
}

async function submit(): Promise<void> {
  const confirmed = detail.value;
  clearErrors();
  nameError.value = nameIssueText(form.name);
  if (!ready.value || confirmed === null || submitting.value || nameError.value) {
    return;
  }
  submitting.value = true;
  try {
    const tool = await install(confirmed);
    ElMessage.success(t('toolStore.dialog.installed'));
    visible.value = false;
    emit('installed', tool);
  } catch (error) {
    onError(error);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    class="install-dialog"
    :title="t('toolStore.dialog.title', { name: pkg.display_name })"
    width="600px"
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('toolStore.dialog.version')" required>
        <VersionSelect v-model="form.version" :versions="options" />
      </ElFormItem>
      <ElFormItem :label="t('toolStore.dialog.name')" :error="nameError" required>
        <ElInput
          v-model="form.name"
          name="name"
          autocomplete="off"
          :maxlength="TOOL_NAME_MAX_LENGTH"
          @input="nameError = ''"
        />
      </ElFormItem>
      <HiddenSubmit />
    </ElForm>
    <div v-loading="chosen.load.loading" class="install-dialog__version">
      <template v-if="detail">
        <InstallBlocks :blocks="detail.blocks" />
        <PermissionSummary
          class="install-dialog__permissions"
          :permissions="detail.permissions"
          :type="detail.type"
          :risk="detail.risk"
        />
        <p class="install-dialog__risk">{{ t(riskKey) }}</p>
      </template>
      <EmptyState v-else-if="chosen.load.failed" :text="toolProblemText(chosen.load.error)">
        <ElButton link type="primary" @click="chosen.reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <PackageProblem v-if="submitError" :error="submitError" />
    </div>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
        {{ t('toolStore.install') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.install-dialog {
  &__version {
    display: flex;
    flex-direction: column;
    gap: 16px;
    min-height: 120px;
  }

  &__permissions {
    padding: 12px 16px;
    background-color: var(--el-fill-color-lighter);
    border-radius: 6px;
  }

  &__risk {
    margin: 0;
    font-size: 13px;
    line-height: 20px;
    color: var(--el-color-warning-dark-2);
  }
}
</style>
