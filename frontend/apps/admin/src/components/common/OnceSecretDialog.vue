<script setup lang="ts">
import { CopyDocument } from '@element-plus/icons-vue';
import { ElButton, ElDialog, ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { copyText } from '@/utils/clipboard';

/**
 * 只显示一次的密钥 / 初始密码：带复制按钮，紧贴密钥提示「关闭后无法再次查看」。
 * 点遮罩、按 Esc 不会关闭，只能点「关闭」。关闭动画结束后触发 closed，父组件在这里清掉密钥。
 * @example
 * <OnceSecretDialog v-model="secretVisible" :title="t('iam.users.initialPassword')"
 *   :secret="initialPassword" @closed="initialPassword = ''">
 *   {{ user.username }}
 * </OnceSecretDialog>
 */
const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  /** 弹框标题，如「初始密码」 */
  title: string;
  /** 只显示这一次的内容 */
  secret: string;
}>();

const emit = defineEmits<{
  /** 关闭动画结束 */
  closed: [];
}>();

defineSlots<{
  /** 密钥上方的补充信息（如对应的用户名） */
  default?: () => unknown;
}>();

const { t } = useI18n();

async function copy(): Promise<void> {
  if (await copyText(props.secret)) {
    ElMessage.success(t('common.copied'));
  } else {
    ElMessage.error(t('common.copyFailed'));
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="title"
    width="440px"
    :close-on-click-modal="false"
    :close-on-press-escape="false"
    append-to-body
    @closed="emit('closed')"
  >
    <div v-if="$slots.default" class="once-secret__context">
      <slot />
    </div>
    <div class="once-secret__box">
      <code class="once-secret__value">{{ secret }}</code>
      <ElButton :icon="CopyDocument" @click="copy">{{ t('common.copy') }}</ElButton>
    </div>
    <p class="once-secret__hint">{{ t('secret.onceHint') }}</p>
    <template #footer>
      <ElButton type="primary" @click="visible = false">{{ t('common.close') }}</ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.once-secret {
  &__context {
    margin-bottom: 8px;
    color: var(--ap-text-secondary);
  }

  &__box {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 8px 8px 8px 12px;
    background: var(--ap-bg-page);
    border: 1px solid var(--ap-border-color);
    border-radius: 6px;
  }

  &__value {
    flex: 1;
    min-width: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 15px;
    color: var(--ap-text-primary);
    word-break: break-all;
    user-select: all;
  }

  &__hint {
    margin: 6px 0 0;
    font-size: 12px;
    color: var(--el-color-warning);
  }
}
</style>
