<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElDescriptions, ElDescriptionsItem } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ProviderOut } from '@/api/modelHub';

defineOptions({ name: 'ProviderConfig' });

/** 供应商的配置（只读）：地址、鉴权、各协议、方言、批量上限、重排地址、代理和限流 */
const props = defineProps<{
  provider: ProviderOut;
}>();

const COLUMNS = 2;

interface ConfigItem {
  key: string;
  label: string;
  value: string;
  /** 地址类的占满一行 */
  wide?: boolean;
}

const { t } = useI18n();

function enumText(group: string, value: string | null | undefined): string {
  return value ? t(`models.${group}.${value}`) : EMPTY_VALUE;
}

function plain(value: string | number | null | undefined): string {
  return value === null || value === undefined || value === '' ? EMPTY_VALUE : String(value);
}

const items = computed<ConfigItem[]>(() => {
  const p = props.provider;
  const form = (key: string): string => t(`models.providers.form.${key}`);
  return [
    { key: 'baseUrl', label: form('baseUrl'), value: plain(p.base_url), wide: true },
    { key: 'authType', label: form('authType'), value: enumText('authType', p.auth_type) },
    { key: 'dialect', label: form('dialect'), value: enumText('dialect', p.dialect) },
    { key: 'protocol', label: form('protocol'), value: enumText('protocol', p.chat_protocol) },
    {
      key: 'embedProtocol',
      label: form('embedProtocol'),
      value: enumText('protocol', p.embed_protocol),
    },
    {
      key: 'rerankProtocol',
      label: form('rerankProtocol'),
      value: enumText('protocol', p.rerank_protocol),
    },
    { key: 'embedBatchLimit', label: form('embedBatchLimit'), value: plain(p.embed_batch_limit) },
    { key: 'rerankUrl', label: form('rerankUrl'), value: plain(p.rerank_url), wide: true },
    { key: 'proxyUrl', label: form('proxyUrl'), value: plain(p.proxy_url), wide: true },
    { key: 'rpm', label: t('models.rateLimit.rpm'), value: plain(p.rate_limits?.rpm) },
    { key: 'burst', label: t('models.rateLimit.burst'), value: plain(p.rate_limits?.burst) },
  ];
});
</script>

<template>
  <ElDescriptions class="provider-config" :column="COLUMNS" border>
    <ElDescriptionsItem
      v-for="item in items"
      :key="item.key"
      :label="item.label"
      :span="item.wide ? COLUMNS : 1"
    >
      <span :class="['provider-config__value', `provider-config__${item.key}`]">
        {{ item.value }}
      </span>
    </ElDescriptionsItem>
  </ElDescriptions>
</template>

<style scoped lang="scss">
.provider-config {
  &__value {
    word-break: break-all;
  }
}
</style>
