<script setup lang="ts">
import { ElButton, ElDialog, vLoading } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { InstallBlockOut, PermissionDiffOut } from '@/api/store';
import type { ToolStatus } from '@/api/tools';
import InstallBlocks from './InstallBlocks.vue';
import PackageProblem from './PackageProblem.vue';
import PermissionChanges from './PermissionChanges.vue';

/**
 * 换版本的确认框（store-v1.md 7.3、7.4、12.2），升级和切换共用：列出权限变化，写明所有绑定马上改用新版本；
 * 被吊销的工具换过去以后是停用的。装不了的原因、提交失败的原因写在变化上面，对话框不关；提交途中不能关。
 * 默认插槽在最上面，放选版本、没取到时的重试。
 */
defineOptions({ name: 'VersionChangeDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  title: string;
  confirmText: string;
  /** 要换成的版本 */
  version: string;
  toolStatus: ToolStatus;
  /** 权限变化取到了，能确认了；为 false 时不列变化 */
  loaded: boolean;
  loading: boolean;
  diff: PermissionDiffOut | null;
  blocks: readonly InstallBlockOut[];
  /** 提交失败的原因 */
  error: unknown;
  submitting: boolean;
}>();

const emit = defineEmits<{
  submit: [];
}>();

defineSlots<{
  default?: () => unknown;
}>();

const { t } = useI18n();
const ready = computed(() => props.loaded && !props.loading && props.blocks.length === 0);
const consequence = computed(() => {
  const key = props.toolStatus === 'revoked' ? 'leftDisabled' : 'allBindings';
  return t(`toolPackage.versions.${key}`, { version: props.version });
});
</script>

<template>
  <ElDialog
    v-model="visible"
    class="version-change"
    :title="title"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <div v-loading="loading" class="version-change__body" :class="{ 'is-waiting': !loaded }">
      <slot />
      <InstallBlocks :blocks="blocks" />
      <PackageProblem v-if="error" :error="error" />
      <template v-if="loaded">
        <PermissionChanges class="version-change__permissions" :diff="diff" />
        <p class="version-change__note">{{ consequence }}</p>
      </template>
    </div>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="emit('submit')">
        {{ confirmText }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.version-change {
  &__body {
    display: flex;
    flex-direction: column;
    gap: 16px;

    // 给加载动画留位置
    &.is-waiting {
      min-height: 96px;
    }
  }

  &__permissions {
    padding: 12px 16px;
    background-color: var(--el-fill-color-lighter);
    border-radius: 6px;
  }

  &__note {
    margin: 0;
    font-size: 13px;
    line-height: 20px;
    color: var(--el-color-warning-dark-2);
  }
}
</style>
