<script setup lang="ts">
import { computed } from 'vue';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import ModelSummary from '../../controls/ModelSummary.vue';
import type { NodeCardProps } from '../spec';
import { bindingLabel } from '../tool/toolConfig';

/**
 * 技能节点的画布卡片正文（store-v1.md 12.3）：技能名、模型名，没选的不显示。技能名从页面提供的绑定列表取
 * （useAgentTools，各卡片共用一份），没有列表、绑定已删或还没拉回来时不显示。
 */
defineOptions({ name: 'SkillCard' });

const props = defineProps<NodeCardProps<'skill'>>();

const tools = useAgentTools();
tools?.bindings.ensure();

const config = computed(() => props.node.config);
const name = computed(() => {
  const binding = tools?.bindings.byId(config.value?.skill_binding_id);
  return tools && binding ? bindingLabel(binding, tools.bindings.items.value) : '';
});
</script>

<template>
  <div class="skill-card">
    <p v-if="name" class="skill-card__name" :title="name">{{ name }}</p>
    <ModelSummary :target="config?.model?.model_or_route" />
  </div>
</template>

<style scoped lang="scss">
.skill-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;

  &__name {
    margin: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 12px;
    line-height: 20px;
    color: var(--el-text-color-regular);
    white-space: nowrap;
  }
}
</style>
