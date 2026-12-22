<script setup lang="ts">
import { computed } from 'vue';
import type { NodeCardProps } from '../spec';
import { urlHost } from './url';

/**
 * HTTP 请求的画布卡片正文（admin-agent-v1.md 第 4.4 节）：方法和主机。主机取地址里写死的部分；
 * 地址还没填、主机里有占位符时只显示方法。
 */
defineOptions({ name: 'HttpRequestCard' });

const props = defineProps<NodeCardProps<'http_request'>>();

const method = computed(() => props.node.config?.method ?? 'GET');
const host = computed(() => urlHost(props.node.config?.url ?? ''));
</script>

<template>
  <p class="http-request-card" :title="host">
    <span class="http-request-card__method">{{ method }}</span>
    <span v-if="host" class="http-request-card__host">{{ host }}</span>
  </p>
</template>

<style scoped lang="scss">
.http-request-card {
  display: flex;
  gap: 6px;
  min-width: 0;
  margin: 0;
  font-size: 12px;
  line-height: 20px;

  &__method {
    flex-shrink: 0;
    font-weight: 500;
    color: var(--ap-text-primary);
  }

  &__host {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--el-text-color-regular);
    white-space: nowrap;
  }
}
</style>
