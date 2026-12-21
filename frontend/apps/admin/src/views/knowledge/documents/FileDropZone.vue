<script setup lang="ts">
import { computed, ref } from 'vue';

/**
 * 拖放区：把文件拖进来时高亮边框，松开后交出文件。disabled 时不接收（浏览器按默认处理）。
 * dragenter / dragleave 在子元素之间移动时也会触发，用计数判断是否还在区域里。
 */
const props = withDefaults(
  defineProps<{
    disabled?: boolean;
  }>(),
  { disabled: false },
);

const emit = defineEmits<{
  files: [files: File[]];
}>();

defineSlots<{
  default?: () => unknown;
}>();

const depth = ref(0);
const over = computed(() => depth.value > 0);

function carriesFiles(event: DragEvent): boolean {
  return !props.disabled && Boolean(event.dataTransfer?.types.includes('Files'));
}

function onEnter(event: DragEvent): void {
  if (carriesFiles(event)) {
    event.preventDefault();
    depth.value += 1;
  }
}

function onOver(event: DragEvent): void {
  if (carriesFiles(event) && event.dataTransfer) {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
  }
}

function onLeave(): void {
  depth.value = Math.max(depth.value - 1, 0);
}

function onDrop(event: DragEvent): void {
  depth.value = 0;
  if (props.disabled) {
    return;
  }
  event.preventDefault();
  const files = Array.from(event.dataTransfer?.files ?? []);
  if (files.length > 0) {
    emit('files', files);
  }
}
</script>

<template>
  <div
    class="file-drop-zone"
    :class="{ 'is-over': over }"
    @dragenter="onEnter"
    @dragover="onOver"
    @dragleave="onLeave"
    @drop="onDrop"
  >
    <slot />
  </div>
</template>

<style scoped lang="scss">
.file-drop-zone {
  position: relative;

  &.is-over::after {
    position: absolute;
    inset: 0;
    pointer-events: none;
    content: '';
    background: var(--el-color-primary-light-9);
    border: 2px dashed var(--el-color-primary);
    border-radius: 4px;
    opacity: 0.6;
  }
}
</style>
