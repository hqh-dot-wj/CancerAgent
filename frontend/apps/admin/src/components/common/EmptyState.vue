<script setup lang="ts">
/**
 * 空态：一句话「暂无××」，不写教程。只有需要引导下一步时才在默认插槽放一个操作按钮。
 * @example <EmptyState :text="t('iam.users.empty')" />
 */
defineProps<{
  /** 如「暂无用户」 */
  text: string;
}>();

defineSlots<{
  /** 可选的下一步操作（一个按钮） */
  default?: () => unknown;
}>();
</script>

<template>
  <div class="empty-state">
    <p class="empty-state__text">{{ text }}</p>
    <div v-if="$slots.default" class="empty-state__actions">
      <slot />
    </div>
  </div>
</template>

<style scoped lang="scss">
.empty-state {
  display: flex;
  flex-direction: column;
  gap: 12px;
  align-items: center;
  justify-content: center;
  padding: 32px 16px;

  &__text {
    margin: 0;
    font-size: 14px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
  }
}
</style>
