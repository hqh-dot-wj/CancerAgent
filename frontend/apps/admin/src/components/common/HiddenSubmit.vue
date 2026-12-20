<script setup lang="ts">
/**
 * 表单里看不见的提交按钮。弹窗的按钮放在 #footer（表单外）时表单内没有提交按钮，
 * 有多个输入框的表单按回车浏览器不会提交（隐式提交要靠表单内的提交按钮）；放一个它进去即可。
 * 不用 display: none（各浏览器对不显示的默认按钮是否做隐式提交不一致），按读屏隐藏的方式藏起来，
 * 也不进 Tab 顺序、不给读屏：表单真正的提交按钮仍是 #footer 里那个。
 * @example
 * <ElForm @submit.prevent="submit">
 *   <ElFormItem>…</ElFormItem>
 *   <HiddenSubmit />
 * </ElForm>
 */
defineOptions({ name: 'HiddenSubmit' });
</script>

<template>
  <button type="submit" class="hidden-submit" tabindex="-1" aria-hidden="true" />
</template>

<style scoped lang="scss">
.hidden-submit {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  white-space: nowrap;
  border: 0;
  clip-path: inset(50%);
}
</style>
