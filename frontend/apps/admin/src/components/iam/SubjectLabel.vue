<script setup lang="ts">
import { Avatar, OfficeBuilding, User } from '@element-plus/icons-vue';
import { ElIcon } from 'element-plus';
import { computed, type Component } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SubjectOut, SubjectType } from '@/api/directory';

defineOptions({ name: 'SubjectLabel' });

const props = withDefaults(
  defineProps<{
    subject: Pick<SubjectOut, 'subject_type' | 'name' | 'detail'>;
    /** 只显示名字（如下拉框已选的标签里） */
    nameOnly?: boolean;
  }>(),
  { nameOnly: false },
);

const ICONS: Record<SubjectType, Component> = {
  user: User,
  group: OfficeBuilding,
  everyone: Avatar,
};

const { t } = useI18n();

const icon = computed(() => ICONS[props.subject.subject_type]);
const typeName = computed(() => t(`iam.subject.types.${props.subject.subject_type}`));
const detail = computed(() => (props.nameOnly ? '' : (props.subject.detail ?? '')));
</script>

<template>
  <span class="subject-label">
    <ElIcon class="subject-label__icon" role="img" :aria-label="typeName">
      <component :is="icon" />
    </ElIcon>
    <span class="subject-label__name">{{ subject.name }}</span>
    <span v-if="detail" class="subject-label__detail">{{ detail }}</span>
  </span>
</template>

<style scoped lang="scss">
.subject-label {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  min-width: 0;
  max-width: 100%;
  vertical-align: middle;

  &__icon {
    flex: none;
    color: var(--el-text-color-secondary);
  }

  &__name {
    flex: none;
    color: var(--el-text-color-primary);
  }

  &__detail {
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 12px;
    color: var(--el-text-color-secondary);
    white-space: nowrap;
  }
}
</style>
