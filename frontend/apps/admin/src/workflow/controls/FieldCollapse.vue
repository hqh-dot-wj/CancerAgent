<script setup lang="ts">
import { ElCollapse, ElCollapseItem } from 'element-plus';
import { computed } from 'vue';
import { EXPAND_EVENT } from './fieldFocus';

/**
 * 只有一项的折叠面板，表单和配置面板里收起不常改的字段（「高级」「检索参数」）。
 * 按问题定位到里面的字段时自己展开：focusFieldIn 在 data-collapse 元素上派发 EXPAND_EVENT。
 * open 可以双向绑定，不绑时自己记。
 */
defineOptions({ name: 'FieldCollapse' });

const props = defineProps<{
  /** ElCollapseItem 的 name，也写在 data-collapse 上 */
  name: string;
  title: string;
}>();

const open = defineModel<boolean>('open', { default: false });

defineSlots<{ default?: () => unknown }>();

const openNames = computed({
  get: () => (open.value ? [props.name] : []),
  set: (names: string[]) => {
    open.value = names.includes(props.name);
  },
});

function expand(): void {
  open.value = true;
}
</script>

<template>
  <ElCollapse v-model="openNames" class="field-collapse">
    <!-- data-collapse 和监听都落在 ElCollapseItem 的根元素上 -->
    <ElCollapseItem
      :name="name"
      :title="title"
      :data-collapse="name"
      v-on="{ [EXPAND_EVENT]: expand }"
    >
      <slot />
    </ElCollapseItem>
  </ElCollapse>
</template>
