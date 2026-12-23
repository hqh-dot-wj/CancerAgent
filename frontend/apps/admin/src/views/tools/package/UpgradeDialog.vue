<script setup lang="ts">
import { ElButton, ElMessage } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type ToolPackageOut, upgradePackage } from '@/api/packages';
import type { ToolOut } from '@/api/tools';
import EmptyState from '@/components/common/EmptyState.vue';
import { toolProblemText } from '../problems';
import { useStoreVersion } from '../store/useStoreVersion';
import { preferredUpgrade } from './upgrades';
import VersionChangeDialog from './VersionChangeDialog.vue';
import VersionSelect from './VersionSelect.vue';

/**
 * 升级到仓库里更高的版本（store-v1.md 7.3、12.2），要 tool.install。权限变化、装不了的原因按选中的版本从
 * 目录取，没取到时写原因、能重试。提交时带上看过的权限摘要值；没升成多半是这期间有变化（目录变了、别人先升了），
 * 留着原因重新取，请人再确认一遍，同时 emit failed，由页面重新取工具和包。
 */
defineOptions({ name: 'PackageUpgradeDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  tool: ToolOut;
  pkg: ToolPackageOut;
}>();

const emit = defineEmits<{
  changed: [];
  failed: [];
}>();

const { t } = useI18n();
const version = ref('');
const submitError = shallowRef<unknown>();
const submitting = ref(false);
// 打开以后才取
const chosen = useStoreVersion(
  () => props.pkg.package_id,
  () => (visible.value ? version.value : ''),
);
const detail = computed(() => chosen.detail.value);

watch(
  visible,
  (open) => {
    if (open) {
      version.value = preferredUpgrade(props.pkg.upgrades);
      submitError.value = undefined;
    }
  },
  { immediate: true },
);
watch(version, () => {
  submitError.value = undefined;
});

async function submit(): Promise<void> {
  const confirmed = detail.value;
  if (confirmed === null || submitting.value) {
    return;
  }
  submitting.value = true;
  submitError.value = undefined;
  try {
    await upgradePackage(props.tool.id, {
      version: confirmed.version,
      permissions_sha256: confirmed.permissions_sha256,
    });
    ElMessage.success(t('toolPackage.versions.upgraded', { version: confirmed.version }));
    visible.value = false;
    emit('changed');
  } catch (error) {
    submitError.value = error;
    void chosen.reload();
    emit('failed');
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <VersionChangeDialog
    v-model="visible"
    :title="t('toolPackage.versions.upgradeTo', { version })"
    :confirm-text="t('toolPackage.versions.upgrade')"
    :version="version"
    :tool-status="tool.status"
    :loaded="detail !== null"
    :loading="chosen.load.loading"
    :diff="detail?.changes ?? null"
    :blocks="detail?.blocks ?? []"
    :error="submitError"
    :submitting="submitting"
    @submit="submit"
  >
    <VersionSelect v-if="pkg.upgrades.length > 1" v-model="version" :versions="pkg.upgrades" />
    <EmptyState v-if="chosen.load.failed" :text="toolProblemText(chosen.load.error)">
      <ElButton link type="primary" @click="chosen.reload">{{ t('common.retry') }}</ElButton>
    </EmptyState>
  </VersionChangeDialog>
</template>
