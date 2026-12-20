<script setup lang="ts">
import { type ComponentSize, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { GrantLevel } from '@/api/grants';
import { levelOptions } from './rules';

defineOptions({ name: 'LevelSelect' });

/**
 * 授权级别下拉：只列可授的级别（后端的 grantable_levels）。当前值不在其中时
 * （如「管理」级被授权人看自己那一行）也显示它的名字，但不能再选回去。
 * 受控用法：:model-value="row.level" @update:model-value="…"，父组件不改值时显示不变。
 * @example <LevelSelect v-model="level" :levels="data.grantable_levels" />
 */
const props = withDefaults(
  defineProps<{
    /** 可选的级别 */
    levels: readonly GrantLevel[];
    size?: ComponentSize;
    disabled?: boolean;
    /** 默认「级别」 */
    placeholder?: string;
  }>(),
  { size: undefined, disabled: false, placeholder: undefined },
);

const model = defineModel<GrantLevel | undefined>();

const { t } = useI18n();

const options = computed(() => levelOptions(props.levels, model.value));
const placeholderText = computed(() => props.placeholder ?? t('grant.level'));
</script>

<template>
  <ElSelect
    v-model="model"
    class="level-select"
    :size="size"
    :disabled="disabled"
    :placeholder="placeholderText"
    :aria-label="placeholderText"
  >
    <ElOption
      v-for="option in options"
      :key="option.value"
      :value="option.value"
      :label="t(`grant.levels.${option.value}`)"
      :disabled="option.disabled"
    />
  </ElSelect>
</template>

<style scoped lang="scss">
.level-select {
  width: 120px;
}
</style>
