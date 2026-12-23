<script setup lang="ts">
import { MagicStick, Operation } from '@element-plus/icons-vue';
import { ElIcon } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { storeIconUrl } from '@/api/store';
import type { ToolType } from '@/api/toolFunctions';

/**
 * 包的图标（store-v1.md 7.7、12.1）：平台从校验过的包里取出来的 PNG，登录态在 Cookie 里，用 <img> 直接取。
 * 没有图标、取不到时用类型图标占位。
 */
defineOptions({ name: 'PackageIcon' });

const props = withDefaults(
  defineProps<{
    packageId: string;
    type: ToolType;
    /** 图标所在的版本；还没有正式版时为 null */
    version: string | null;
    hasIcon: boolean;
    large?: boolean;
  }>(),
  { large: false },
);

const broken = ref(false);
const url = computed(() =>
  props.hasIcon && props.version ? storeIconUrl(props.packageId, props.version) : '',
);
const placeholder = computed(() => (props.type === 'skill' ? MagicStick : Operation));

watch(url, () => {
  broken.value = false;
});
</script>

<template>
  <span class="package-icon" :class="{ 'is-large': large }" aria-hidden="true">
    <img
      v-if="url && !broken"
      class="package-icon__image"
      :src="url"
      alt=""
      loading="lazy"
      @error="broken = true"
    />
    <ElIcon v-else class="package-icon__placeholder"><component :is="placeholder" /></ElIcon>
  </span>
</template>

<style scoped lang="scss">
.package-icon {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  overflow: hidden;
  font-size: 18px;
  color: var(--ap-text-secondary);
  background-color: var(--el-fill-color-light);
  border-radius: 8px;

  &.is-large {
    width: 56px;
    height: 56px;
    font-size: 28px;
    border-radius: 12px;
  }

  &__image {
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
}
</style>
