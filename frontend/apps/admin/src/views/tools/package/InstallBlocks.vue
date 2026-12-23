<script setup lang="ts">
import type { InstallBlockOut } from '@/api/store';

/** 这个版本现在不能安装、不能升级的原因，一条一句（store-v1.md 7.2）；说明由后端按当前状态写好 */
defineOptions({ name: 'InstallBlocks' });

defineProps<{
  blocks: readonly InstallBlockOut[];
}>();
</script>

<template>
  <ul v-if="blocks.length > 0" class="install-blocks" role="alert">
    <li v-for="block in blocks" :key="block.code">{{ block.message }}</li>
  </ul>
</template>

<style scoped lang="scss">
.install-blocks {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 12px 8px 28px;
  margin: 0;
  font-size: 13px;
  line-height: 20px;
  color: var(--el-color-danger);
  list-style: disc;
  background-color: var(--el-color-danger-light-9);
  border-radius: 6px;
}
</style>
