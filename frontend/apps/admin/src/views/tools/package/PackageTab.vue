<script setup lang="ts">
import type { ToolOut } from '@/api/tools';
import type { ToolTab } from '../detail/tabs';
import SkillTab from '../skill/SkillTab.vue';
import ConfigTab from './ConfigTab.vue';
import OverviewTab from './OverviewTab.vue';
import PackageOperationsTab from './PackageOperationsTab.vue';
import PackageVersionsTab from './PackageVersionsTab.vue';

/** 从仓库装的工具自己的页签（store-v1.md 12.2）；设置、授权、引用和别的工具共用，在 ToolDetailView */
defineOptions({ name: 'PackageTab' });

defineProps<{
  tab: ToolTab;
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();
</script>

<template>
  <OverviewTab v-if="tab === 'overview'" :tool="tool" />
  <SkillTab v-else-if="tab === 'skill'" :tool="tool" />
  <ConfigTab v-else-if="tab === 'config'" :tool="tool" @changed="emit('changed')" />
  <PackageOperationsTab v-else-if="tab === 'operations'" :tool="tool" />
  <PackageVersionsTab v-else :tool="tool" @changed="emit('changed')" />
</template>
