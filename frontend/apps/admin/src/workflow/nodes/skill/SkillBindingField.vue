<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolBindingOut } from '@/api/toolBindings';
import StatusTag from '@/components/common/StatusTag.vue';
import BindingDialog from '@/views/agents/bindings/BindingDialog.vue';
import { toolUsable } from '@/views/agents/bindings/bindingForm';
import { isOfKind } from '@/views/agents/bindings/bindingKinds';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { GraphOp } from '../../dsl/graph';
import { bindingLabel } from '../tool/toolConfig';

/**
 * 技能节点的「技能」（config.skill_binding_id，store-v1.md 11.1）：从这个智能体的技能绑定里选一个。
 * 停用、吊销的标出状态，不能新选；已卸载的绑定随工具一起删了，还选着它时补一项「已删除」。
 * 当前选的不是技能时（手写的图）照样列出名字，问题显示在下面。
 * 有 edit 时能就地添加技能，还没选时直接选上；也能编辑选中的绑定：流程里不一定有智能体节点，
 * 缺的配置要有地方填。绑定从页面提供的上下文取，没有时只显示配置里的值。
 */
defineOptions({ name: 'SkillBindingField' });

const props = defineProps<{ nodeId: string; value: string }>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

interface SkillOption {
  readonly id: string;
  readonly label: string;
  /** 不能用的原因，能用时为空 */
  readonly status: string;
}

const { t } = useI18n();
const tools = useAgentTools();
tools?.bindings.ensure();
const dialogOpen = ref(false);
const editing = ref<ToolBindingOut | null>(null);

const loading = computed(() => tools?.bindings.load.loading ?? false);
const editable = computed(() => tools?.canEdit.value ?? false);
const current = computed(() => tools?.bindings.byId(props.value));
/** 能就地编辑的：不是技能的绑定不在这里改，同智能体节点的「技能」一组 */
const editTarget = computed(() =>
  current.value && isOfKind(current.value, 'skill') ? current.value : null,
);

function optionOf(binding: ToolBindingOut, all: readonly ToolBindingOut[]): SkillOption {
  const status = toolUsable(binding) ? '' : t(`agentTools.bindings.status.${binding.tool.status}`);
  return { id: binding.id, label: bindingLabel(binding, all), status };
}

const options = computed<SkillOption[]>(() => {
  const loaded = tools?.bindings.items.value ?? [];
  const listed = loaded
    .filter((item) => isOfKind(item, 'skill') || item.id === props.value)
    .map((item) => optionOf(item, loaded));
  const gone = props.value !== '' && !current.value && (tools?.bindings.ready.value ?? false);
  return gone
    ? [...listed, { id: props.value, label: props.value, status: t('agentTools.bindings.missing') }]
    : listed;
});

function pick(id: string): void {
  if (id !== props.value) {
    emit('apply', configOp(props.nodeId, ['skill_binding_id'], id));
  }
}

function openDialog(binding: ToolBindingOut | null): void {
  editing.value = binding;
  dialogOpen.value = true;
}

function saved(binding: ToolBindingOut): void {
  tools?.bindings.put(binding);
  if (props.value === '') {
    pick(binding.id);
  }
}
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/skill_binding_id"
    :label="t('agentNodes.fields.skill')"
  >
    <ElSelect
      :model-value="value"
      filterable
      :loading="loading"
      :placeholder="t('agentNodes.fields.skill')"
      :aria-label="t('agentNodes.fields.skill')"
      :no-data-text="t('agentTools.skills.empty')"
      @update:model-value="pick"
    >
      <ElOption
        v-for="option in options"
        :key="option.id"
        :value="option.id"
        :label="option.label"
        :disabled="(option.status !== '' && option.id !== value) || undefined"
      >
        <span class="skill-binding-field__option">
          <span class="skill-binding-field__name">{{ option.label }}</span>
          <StatusTag v-if="option.status" :label="option.status" />
        </span>
      </ElOption>
    </ElSelect>
    <div v-if="editable" class="skill-binding-field__actions">
      <ElButton :icon="Plus" @click="openDialog(null)">{{ t('agentTools.skills.add') }}</ElButton>
      <ElButton v-if="editTarget" link type="primary" @click="openDialog(editTarget)">
        {{ t('agentTools.bindings.edit') }}
      </ElButton>
    </div>
  </IssueFormItem>
  <BindingDialog
    v-if="tools && editable"
    v-model="dialogOpen"
    :agent-id="tools.agentId"
    :binding="editing"
    kind="skill"
    @saved="saved"
  />
</template>

<style scoped lang="scss">
.skill-binding-field {
  &__option {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
  }

  &__name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  &__actions {
    display: flex;
    gap: 12px;
    align-items: center;
    width: 100%;
    margin-top: 8px;
  }
}
</style>
