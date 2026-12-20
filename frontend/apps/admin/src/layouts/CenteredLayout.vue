<script setup lang="ts">
/** 居中的单卡片页面：登录、改密、403、404（不带菜单和顶部栏） */
defineSlots<{
  default?: () => unknown;
}>();
</script>

<template>
  <main class="centered-layout">
    <div class="centered-layout__panel">
      <slot />
    </div>
  </main>
</template>

<style scoped lang="scss">
.centered-layout {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100%;
  padding: 24px;
  background: var(--ap-bg-page);

  &__panel {
    width: 100%;
    max-width: 400px;
    padding: 32px;
    background: var(--ap-bg-surface);
    border: 1px solid var(--ap-border-color);
    border-radius: 8px;
  }
}
</style>
