<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ConnectionTestOut } from '@/api/tools';

/** 连接测试的读数：服务自报的名称和版本、协商出的协议版本 */
defineOptions({ name: 'ServerReadouts' });

const props = defineProps<{
  preview: Pick<ConnectionTestOut, 'server_info' | 'protocol_version'>;
}>();

const { t } = useI18n();

const server = computed(() => {
  const info = props.preview.server_info;
  const name = info?.title || info?.name;
  return [name, info?.version].filter(Boolean).join(' ');
});
</script>

<template>
  <div class="server-readouts">
    <span v-if="server" class="server-readouts__reading">
      <span class="server-readouts__label">{{ t('tools.preview.server') }}</span>
      <span class="server-readouts__value">{{ server }}</span>
    </span>
    <span class="server-readouts__reading">
      <span class="server-readouts__label">{{ t('tools.preview.protocol') }}</span>
      <span class="server-readouts__value">{{ preview.protocol_version }}</span>
    </span>
  </div>
</template>

<style scoped lang="scss">
.server-readouts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  align-items: baseline;

  &__reading {
    display: flex;
    gap: 6px;
    align-items: baseline;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    color: var(--ap-text-primary);
  }
}
</style>
