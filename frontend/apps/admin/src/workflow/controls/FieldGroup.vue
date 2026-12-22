<script setup lang="ts">
/**
 * 配置面板里的一组字段（模型、提示词、输出……）：字段多、分了几组的面板才用，标题就是组名。
 * 只有一组字段的面板不用它，不另起标题。
 */
defineOptions({ name: 'FieldGroup' });

defineProps<{ title: string }>();

defineSlots<{ default?: () => unknown }>();
</script>

<template>
  <section class="field-group">
    <h3 class="field-group__title">{{ title }}</h3>
    <slot />
  </section>
</template>

<style scoped lang="scss">
.field-group {
  margin-bottom: 8px;

  &__title {
    margin: 0 0 12px;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }
}
</style>
