<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElInput } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import TemplateEditor from '../../controls/TemplateEditor.vue';
import { type ConfigPath, configPointer, type GraphOp } from '../../dsl/graph';
import type { Graph } from '../../dsl/types';
import { HTTP_PAIR_NAME_MAX_LENGTH, HTTP_PAIRS_MAX, type HttpPair } from './httpRequest';

/**
 * 名值对的行编辑：查询参数、请求头、表单请求体（admin-agent-v1.md 第 4.4 节）。每行名称加值（模板编辑器），
 * 最多 20 行；问题按 <base>/<下标>/name、value 对上，整个列表的问题（如数量）在「添加」下。
 * 改一格 emit 这一格，增删 emit 整个列表。只读跟着所在 ElForm 的 disabled。
 */
defineOptions({ name: 'HttpPairs' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  /** 列表在 config 里的路径：['query']、['headers']、['body', 'form'] */
  base: ConfigPath;
  pairs: readonly HttpPair[];
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const full = computed(() => props.pairs.length >= HTTP_PAIRS_MAX);
const listPointer = computed(() => configPointer(props.base));

function apply(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.nodeId, [...props.base, ...path], value));
}

function add(): void {
  apply([], [...props.pairs, { name: '', value: '' }]);
}

function remove(index: number): void {
  apply(
    [],
    props.pairs.filter((_, at) => at !== index),
  );
}

function pointer(index: number, key: keyof HttpPair): string {
  return configPointer([...props.base, index, key]);
}
</script>

<template>
  <div class="http-pairs">
    <div v-for="(pair, index) in pairs" :key="index" class="http-pairs__row">
      <IssueFormItem :node-id="nodeId" :path="pointer(index, 'name')">
        <ElInput
          :model-value="pair.name"
          :maxlength="HTTP_PAIR_NAME_MAX_LENGTH"
          :placeholder="t('agentNodes.http.pairName')"
          :aria-label="t('agentNodes.http.pairName')"
          @update:model-value="apply([index, 'name'], $event)"
        />
      </IssueFormItem>
      <IssueFormItem :node-id="nodeId" :path="pointer(index, 'value')">
        <TemplateEditor
          :model-value="pair.value"
          :graph="graph"
          :node-id="nodeId"
          :placeholder="t('agentNodes.http.pairValue')"
          :aria-label="t('agentNodes.http.pairValue')"
          @update:model-value="apply([index, 'value'], $event)"
        />
      </IssueFormItem>
      <ElButton
        class="http-pairs__remove"
        :icon="Delete"
        text
        :aria-label="t('agentNodes.http.remove')"
        :title="t('agentNodes.http.remove')"
        @click="remove(index)"
      />
    </div>
    <IssueFormItem class="http-pairs__add" :node-id="nodeId" :path="listPointer">
      <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
      <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
        {{ t('agentNodes.http.add') }}
      </ElButton>
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.http-pairs {
  width: 100%;

  &__row {
    display: grid;
    grid-template-columns: minmax(0, 2fr) minmax(0, 3fr) 32px;
    gap: 0 8px;
    align-items: start;
  }

  &__remove {
    margin-top: 4px;
  }

  &__add {
    margin-bottom: 0;
  }
}
</style>
