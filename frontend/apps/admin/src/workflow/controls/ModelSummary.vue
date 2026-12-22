<script setup lang="ts">
import { computed } from 'vue';
import { useTargetCatalog } from '@/components/model';

/**
 * 卡片上的模型名：模型显示名或路由别名，从页面提供的目录取（useTargetCatalog）；
 * 目录里查不到的（没有使用权、删了）显示原值。没选模型时不渲染。
 */
defineOptions({ name: 'ModelSummary' });

const props = withDefaults(defineProps<{ target?: string | null }>(), { target: null });

const catalog = useTargetCatalog();
const label = computed(() => catalog.targetLabel(props.target));
</script>

<template>
  <p v-if="label" class="model-summary" :title="label">{{ label }}</p>
</template>

<style scoped lang="scss">
.model-summary {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 12px;
  line-height: 20px;
  color: var(--el-text-color-regular);
  white-space: nowrap;
}
</style>
