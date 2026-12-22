<script setup lang="ts">
import OutletHandle from './OutletHandle.vue';

/**
 * 多出口节点卡片里的一行（admin-agent-v1.md 第 4.4、15 节）：行里写出口名，右侧是出口和「+」。
 * - 条件分支、问题分类（M2.3 起还有人工输入）的卡片正文按 spec.outlets(config) 的顺序，每个出口放一行；
 * - 出口恰好只有一个 out 的节点不用它，外框自己画出口；
 * - 只读画布里没有「+」。
 * props、插槽是契约（M2.2 骨架）；卡片的单元测试里把它换成替身（它要 Vue Flow 的上下文）。
 * 行伸到外框的右边框（抵掉外框正文的内边距 --node-frame-padding），出口就落在边框上、和这一行对齐。
 */
defineOptions({ name: 'OutletRow' });

defineProps<{ outletId: string }>();

defineSlots<{ default?(): unknown }>();
</script>

<template>
  <div class="outlet-row" :data-outlet="outletId">
    <div class="outlet-row__label">
      <slot />
    </div>
    <OutletHandle :outlet-id="outletId" />
  </div>
</template>

<style scoped lang="scss">
.outlet-row {
  position: relative;
  display: flex;
  align-items: center;
  min-height: 24px;

  // 不在外框里（没有这个变量）时两项都不生效，按 0 算
  padding-right: var(--node-frame-padding);
  margin-right: calc(-1 * var(--node-frame-padding));

  &__label {
    flex: 1;
    min-width: 0;
    overflow: hidden;
  }
}
</style>
