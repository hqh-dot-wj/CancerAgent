<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElDescriptions, ElDescriptionsItem, ElDrawer } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type ConnectivityTestOut,
  listModelReferences,
  type ModelOut,
  type ProviderOut,
} from '@/api/modelHub';
import ResourceGrantPanel from '@/components/grant/ResourceGrantPanel.vue';
import { useModelCatalog } from '@/components/model';
import ReferenceSection from '../shared/ReferenceSection.vue';
import ResourceStatusTag from '../shared/ResourceStatusTag.vue';
import ModelActivity from './ModelActivity.vue';
import { modelProviderLabel } from './modelForm';
import { priceFieldsOf, priceOf } from './pricing';
import type { ModelUsage7d } from './useModelUsage7d';
import { usePriceLabels } from './usePriceLabels';

defineOptions({ name: 'ModelDrawer' });

/**
 * 模型详情（字段只读）：近 7 天读数与本页最近一次测试结果；基本信息、单价（按类别列出用到的几项）、
 * 限制、高级（协议覆盖、升级模型、默认参数、接口选项）；有 model.manage 时列出引用和授权。
 * 授权按 IAM 资源 model、模型 id 管理（agent-v1.md 第 18.2、18.3 节），换模型时面板换 key 重建。
 * 宽 840px：授权表各列合计 756px，加上内边距和滚动条才不出横向滚动。
 */
const props = defineProps<{
  model: ModelOut;
  providers: readonly ProviderOut[];
  usage?: ModelUsage7d;
  lastTest?: ConnectivityTestOut;
}>();

const visible = defineModel<boolean>({ required: true });

const COLUMNS = 2;
const JSON_INDENT = 2;

interface Item {
  key: string;
  label: string;
  value: string;
  /** json 用等宽块显示并占满一行 */
  json?: boolean;
}

const { t } = useI18n();
const { has } = useCan();
const catalog = useModelCatalog();
const canManage = computed(() => has('model.manage'));
const { priceLabel, scaleLabel } = usePriceLabels();

function plain(value: string | number | null | undefined): string {
  return value === null || value === undefined || value === '' ? EMPTY_VALUE : String(value);
}

function jsonText(value: Record<string, unknown> | undefined): string {
  return value && Object.keys(value).length > 0
    ? JSON.stringify(value, null, JSON_INDENT)
    : EMPTY_VALUE;
}

function formLabel(key: string): string {
  return t(`models.list.form.${key}`);
}

const capabilities = computed(() =>
  (props.model.capabilities ?? []).map((value) => t(`models.capability.${value}`)),
);

const basics = computed<Item[]>(() => {
  const m = props.model;
  return [
    { key: 'modelName', label: formLabel('modelName'), value: plain(m.model_name) },
    {
      key: 'category',
      label: formLabel('category'),
      value: m.category ? t(`models.category.${m.category}`) : EMPTY_VALUE,
    },
    {
      key: 'provider',
      label: formLabel('provider'),
      value: plain(modelProviderLabel(props.providers, m)),
    },
    {
      key: 'tier',
      label: formLabel('tier'),
      value: m.tier ? t(`models.tier.${m.tier}`) : EMPTY_VALUE,
    },
  ];
});

const prices = computed<Item[]>(() => {
  const { category, pricing } = props.model;
  const scale = pricing?.unit_scale ?? 1;
  const fields = priceFieldsOf(category ?? '');
  const items: Item[] = fields.map((field) => ({
    key: field,
    label: priceLabel(field, category ?? '', scale),
    value: plain(priceOf(pricing, field)),
  }));
  if (fields.includes('unit')) {
    items.push({ key: 'unitScale', label: scaleLabel(category ?? ''), value: plain(scale) });
  }
  return items;
});

const limits = computed<Item[]>(() => {
  const m = props.model;
  return [
    { key: 'maxContext', label: formLabel('maxContext'), value: plain(m.max_context_tokens) },
    { key: 'maxOutput', label: formLabel('maxOutput'), value: plain(m.max_output_tokens) },
    { key: 'ttftTimeout', label: formLabel('ttftTimeout'), value: plain(m.ttft_timeout_seconds) },
    {
      key: 'totalTimeout',
      label: formLabel('totalTimeout'),
      value: plain(m.total_timeout_seconds),
    },
    { key: 'rpm', label: t('models.rateLimit.rpm'), value: plain(m.rate_limits?.rpm) },
    { key: 'burst', label: t('models.rateLimit.burst'), value: plain(m.rate_limits?.burst) },
  ];
});

const options = computed<Item[]>(() => {
  const m = props.model;
  const protocol = m.protocol_override ? t(`models.protocol.${m.protocol_override}`) : EMPTY_VALUE;
  const upgrade = (id: string | null | undefined): string => plain(catalog.targetLabel(id));
  // 升级模型只有对话模型有
  const upgrades: Item[] =
    m.category === 'llm'
      ? [
          {
            key: 'longContextUpgrade',
            label: formLabel('longContextUpgrade'),
            value: upgrade(m.long_context_upgrade_model_id),
          },
          {
            key: 'visionUpgrade',
            label: formLabel('visionUpgrade'),
            value: upgrade(m.vision_upgrade_model_id),
          },
        ]
      : [];
  return [
    { key: 'protocolOverride', label: formLabel('protocolOverride'), value: protocol },
    ...upgrades,
    {
      key: 'defaultParams',
      label: formLabel('defaultParams'),
      value: jsonText(m.default_params),
      json: true,
    },
    {
      key: 'apiOptions',
      label: formLabel('apiOptions'),
      value: jsonText(m.api_options),
      json: true,
    },
  ];
});

const groups = computed(() => [
  { key: 'pricing', title: formLabel('pricing'), items: prices.value },
  { key: 'limits', title: formLabel('limits'), items: limits.value },
  { key: 'advanced', title: t('models.advanced'), items: options.value },
]);
</script>

<template>
  <ElDrawer v-model="visible" class="model-drawer" size="840px" append-to-body>
    <template #header="{ titleId }">
      <div class="model-drawer__head">
        <h2 :id="titleId" class="model-drawer__name">{{ model.display_name }}</h2>
        <ResourceStatusTag :status="model.status" />
      </div>
    </template>
    <ModelActivity class="model-drawer__group" :usage="usage" :last-test="lastTest" />
    <ElDescriptions class="model-drawer__group model-drawer__basics" :column="COLUMNS" border>
      <ElDescriptionsItem v-for="item in basics" :key="item.key" :label="item.label">
        <span :class="`model-drawer__${item.key}`">{{ item.value }}</span>
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="formLabel('capabilities')" :span="COLUMNS">
        <span class="model-drawer__capabilities">
          <template v-if="capabilities.length > 0">
            <span v-for="label in capabilities" :key="label" class="model-drawer__chip">
              {{ label }}
            </span>
          </template>
          <template v-else>{{ EMPTY_VALUE }}</template>
        </span>
      </ElDescriptionsItem>
    </ElDescriptions>
    <ElDescriptions
      v-for="group in groups"
      :key="group.key"
      :class="['model-drawer__group', `model-drawer__${group.key}`]"
      :title="group.title"
      :column="COLUMNS"
      border
    >
      <ElDescriptionsItem
        v-for="item in group.items"
        :key="item.key"
        :label="item.label"
        :span="item.json ? COLUMNS : 1"
      >
        <pre
          v-if="item.json && item.value !== EMPTY_VALUE"
          :class="['model-drawer__json', `model-drawer__${item.key}`]"
          >{{ item.value }}</pre>
        <span v-else :class="`model-drawer__${item.key}`">{{ item.value }}</span>
      </ElDescriptionsItem>
    </ElDescriptions>
    <section v-if="canManage" class="model-drawer__group model-drawer__references">
      <h3 class="model-drawer__title">{{ t('models.references.title') }}</h3>
      <ReferenceSection
        :key="model.id"
        :loader="(signal) => listModelReferences(model.id, signal)"
      />
    </section>
    <section v-if="canManage" class="model-drawer__group model-drawer__grants">
      <h3 class="model-drawer__title">{{ t('models.grants.title') }}</h3>
      <ResourceGrantPanel :key="model.id" resource-type="model" :resource-id="model.id" />
    </section>
  </ElDrawer>
</template>

<style scoped lang="scss">
.model-drawer {
  &__head {
    display: flex;
    gap: 8px;
    align-items: center;
  }

  &__name {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__group + &__group {
    margin-top: 20px;
  }

  &__title {
    margin: 0 0 8px;
    font-size: 16px;
    font-weight: 700;
    color: var(--ap-text-primary);
  }

  &__capabilities {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 4px;
  }

  &__chip {
    padding: 0 6px;
    font-size: 12px;
    line-height: 20px;
    background: var(--ap-bg-surface);
    border: 1px solid var(--ap-border-color);
    border-radius: 4px;
  }

  &__json {
    margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    word-break: break-all;
    white-space: pre-wrap;
  }
}
</style>
