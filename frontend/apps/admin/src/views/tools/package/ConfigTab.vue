<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { computed } from 'vue';
import type { ToolOut } from '@/api/tools';
import FunctionConfigCard from '../function/FunctionConfigCard.vue';

/** 从仓库装的工具的「配置」（store-v1.md 7.6、12.2）：表单和函数工具的配置卡片是同一个；改要 tool.manage */
defineOptions({ name: 'PackageConfigTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { has } = useCan();
const editable = computed(() => has('tool.manage'));
</script>

<template>
  <FunctionConfigCard
    class="package-config"
    :tool="props.tool"
    :editable="editable"
    plain
    @changed="emit('changed')"
  />
</template>

<style scoped lang="scss">
.package-config {
  max-width: 760px;
}
</style>
