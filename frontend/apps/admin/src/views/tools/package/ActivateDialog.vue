<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { activatePackageVersion, type PackageVersionItem } from '@/api/packages';
import type { ToolOut } from '@/api/tools';
import RevocationNote from './RevocationNote.vue';
import VersionChangeDialog from './VersionChangeDialog.vue';

/**
 * 切换到保留着的另一个版本（store-v1.md 7.4、12.2），要 tool.install。权限变化在版本列表里就有；
 * 不看仓库目录，仓库关了、目录过期了也能切换。失败时 emit failed，由页面重新取工具和版本列表；这个版本已经
 * 被吊销、没有保留了的，只留下原因，不能再提交。
 */
defineOptions({ name: 'PackageActivateDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  tool: ToolOut;
  target: PackageVersionItem;
}>();

const emit = defineEmits<{
  changed: [];
  failed: [];
}>();

/** 换不过去了，再试也一样 */
const GONE_CODES: ReadonlySet<string> = new Set([
  'PACKAGE_VERSION_NOT_FOUND',
  'PACKAGE_VERSION_REVOKED',
]);

const { t } = useI18n();
const submitError = shallowRef<unknown>();
const submitting = ref(false);
const gone = computed(
  () => props.target.status === 'revoked' || GONE_CODES.has(problemCode(submitError.value) ?? ''),
);

watch(visible, () => {
  submitError.value = undefined;
});

async function submit(): Promise<void> {
  if (submitting.value) {
    return;
  }
  const { version, permissions_sha256: digest } = props.target;
  submitting.value = true;
  submitError.value = undefined;
  try {
    await activatePackageVersion(props.tool.id, { version, permissions_sha256: digest });
    ElMessage.success(t('toolPackage.versions.activated', { version }));
    visible.value = false;
    emit('changed');
  } catch (error) {
    submitError.value = error;
    emit('failed');
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <VersionChangeDialog
    v-model="visible"
    :title="t('toolPackage.versions.activateTo', { version: target.version })"
    :confirm-text="t('toolPackage.versions.activate')"
    :version="target.version"
    :tool-status="tool.status"
    :loaded="!gone"
    :loading="false"
    :diff="target.changes"
    :blocks="[]"
    :error="submitError"
    :submitting="submitting"
    @submit="submit"
  >
    <RevocationNote v-if="target.revocation" :revocation="target.revocation" />
  </VersionChangeDialog>
</template>
