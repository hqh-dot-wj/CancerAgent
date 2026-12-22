<script setup lang="ts">
import { ElDrawer } from 'element-plus';
import type { ModelRouteOut } from '@/api/modelHub';
import ResourceGrantPanel from '@/components/grant/ResourceGrantPanel.vue';

defineOptions({ name: 'RouteGrantDrawer' });

/**
 * 路由的授权（要 model.manage，由调用方判断）：标题是别名，内容是授权面板。
 * 路由和模型同属 IAM 资源 model，资源 id 用 mrt_ 开头的路由 id，不用 @别名（agent-v1.md 第 18.2 节）。
 * 关闭即卸载面板，再打开时重新拉授权。宽度同模型详情抽屉，授权表不出横向滚动。
 */
defineProps<{
  route: ModelRouteOut;
}>();

const visible = defineModel<boolean>({ required: true });
</script>

<template>
  <ElDrawer
    v-model="visible"
    class="route-grant-drawer"
    size="840px"
    append-to-body
    destroy-on-close
  >
    <template #header="{ titleId }">
      <h2 :id="titleId" class="route-grant-drawer__alias">{{ route.alias }}</h2>
    </template>
    <ResourceGrantPanel :key="route.id" resource-type="model" :resource-id="route.id" />
  </ElDrawer>
</template>

<style scoped lang="scss">
.route-grant-drawer {
  &__alias {
    margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 16px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }
}
</style>
