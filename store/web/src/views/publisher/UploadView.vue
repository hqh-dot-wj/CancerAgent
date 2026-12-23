<script setup lang="ts">
import { UploadFilled } from '@element-plus/icons-vue';
import {
  ElAlert,
  ElIcon,
  ElMessage,
  ElTable,
  ElTableColumn,
  ElUpload,
  type UploadInstance,
  type UploadRequestOptions,
  vLoading,
} from 'element-plus';
import { ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { onBeforeRouteLeave, useRouter } from 'vue-router';
import { type PackageIssue, StoreApiError } from '@/api/http';
import { uploadPackage } from '@/api/packages';
import { problemMessage } from '@/api/problem';
import type { UploadResult } from '@/api/types';
import PageHeader from '@/components/common/PageHeader.vue';
import { versionLocation } from '@/router/routes';
import { revealInvisible } from '@/utils/invisible';
import { PACKAGE_MAX_BYTES } from '@/utils/limits';

/**
 * 上传 .agentpkg：传完直接去版本详情，在那里等检查结果。包不合规时后端逐条给出位置和说明
 * （docs/design/store-v1.md 4.5）。
 */
defineOptions({ name: 'UploadView' });

const EXTENSION = '.agentpkg';

const { t } = useI18n();
const router = useRouter();
const uploader = ref<UploadInstance>();
const uploading = ref(false);
const error = ref('');
const issues = shallowRef<readonly PackageIssue[]>([]);
/** 已经要去别的页面了：结果回来以后只弹提示，不再跳转 */
let left = false;

function setError(reason: string, found: readonly PackageIssue[] = []): void {
  error.value = reason;
  issues.value = found;
}

async function onUploaded({ package: pkg, version }: UploadResult): Promise<void> {
  if (left) {
    ElMessage.success(t('upload.done', { name: pkg.display_name, version: version.version }));
  } else {
    await router.push(versionLocation(pkg.id, version.version));
  }
}

function onFailed(file: File, failure: unknown): void {
  const reason = problemMessage(failure);
  setError(reason, failure instanceof StoreApiError ? failure.issues : []);
  if (left) {
    ElMessage.error(t('upload.failed', { file: file.name, reason }));
  }
}

async function send(file: File): Promise<void> {
  uploading.value = true;
  setError('');
  try {
    await uploadPackage(file).then(onUploaded, (failure) => onFailed(file, failure));
  } finally {
    uploading.value = false;
  }
}

/** 太大的不用传上去再被拒 */
function onPick({ file }: UploadRequestOptions): Promise<void> {
  // 传过的还在组件自己的列表里，不清掉的话下一个就算超过一个了
  uploader.value?.clearFiles();
  if (file.size > PACKAGE_MAX_BYTES) {
    setError(t('errors.PACKAGE_TOO_LARGE'));
    return Promise.resolve();
  }
  return send(file);
}

onBeforeRouteLeave(() => {
  left = true;
});
</script>

<template>
  <div>
    <PageHeader :title="t('menus.upload')" />
    <ElUpload
      ref="uploader"
      v-loading="uploading"
      class="upload"
      drag
      :accept="EXTENSION"
      :limit="1"
      :show-file-list="false"
      :disabled="uploading"
      :http-request="onPick"
      :on-exceed="() => setError(t('upload.onlyOne'))"
    >
      <ElIcon class="upload__icon"><UploadFilled /></ElIcon>
      <div class="upload__text">{{ t('upload.drop', { extension: EXTENSION }) }}</div>
    </ElUpload>
    <ElAlert
      v-if="error"
      class="upload__error"
      type="error"
      :title="error"
      :closable="false"
      show-icon
    />
    <ElTable v-if="issues.length > 0" :data="[...issues]">
      <!-- @vue-generic {PackageIssue} -->
      <ElTableColumn :label="t('upload.columns.path')" min-width="280">
        <template #default="{ row }">
          <span v-if="row.path" class="mono">{{ revealInvisible(row.path) }}</span>
          <span v-else>{{ t('upload.wholePackage') }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {PackageIssue} -->
      <ElTableColumn :label="t('upload.columns.message')" min-width="320">
        <template #default="{ row }">
          <div>{{ revealInvisible(row.message ?? '') }}</div>
          <div class="upload__code mono">{{ row.code }}</div>
        </template>
      </ElTableColumn>
    </ElTable>
  </div>
</template>

<style scoped lang="scss">
.upload {
  max-width: 720px;

  &__icon {
    margin-bottom: 8px;
    font-size: 40px;
    color: var(--ap-text-secondary);
  }

  &__text {
    color: var(--ap-text-secondary);
  }

  &__error {
    margin: 16px 0;
  }

  &__code {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
