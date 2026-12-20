<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SubjectOut } from '@/api/directory';
import type { GrantLevel } from '@/api/grants';
import { type SubjectRef, SubjectPicker } from '@/components/iam';
import LevelSelect from './LevelSelect.vue';
import { lowestLevel } from './rules';

/**
 * 添加授权的一行：选用户 / 部门（/ 全员）+ 级别 +「添加」。
 * 调用方负责只在有 grant 动作和 iam.directory.read 时渲染。submit 返回 true 时清空已选的人。
 */
defineOptions({ name: 'GrantAddForm' });

const props = defineProps<{
  levels: readonly GrantLevel[];
  allowEveryone: boolean;
  /** 已有授权的主体和所有者 */
  exclude: SubjectRef[];
  submit: (subject: SubjectOut, level: GrantLevel) => Promise<boolean>;
}>();

const { t } = useI18n();
const subjects = ref<SubjectOut[]>([]);
const level = ref<GrantLevel | undefined>(lowestLevel(props.levels));
const submitting = ref(false);

const canAdd = computed(() => subjects.value.length > 0 && level.value !== undefined);

// 可授级别变了（如自己的级别被调整）而已选的不在其中时，回到最低级别
watch(
  () => props.levels,
  (levels) => {
    if (level.value === undefined || !levels.includes(level.value)) {
      level.value = lowestLevel(levels);
    }
  },
);

async function add(): Promise<void> {
  const subject = subjects.value[0];
  if (!subject || level.value === undefined || submitting.value) {
    return;
  }
  submitting.value = true;
  try {
    if (await props.submit(subject, level.value)) {
      subjects.value = [];
    }
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="grant-add">
    <div class="grant-add__subject">
      <SubjectPicker
        v-model="subjects"
        :types="['user', 'group']"
        :allow-everyone="allowEveryone"
        :exclude="exclude"
      />
    </div>
    <LevelSelect v-model="level" :levels="levels" />
    <ElButton type="primary" :disabled="!canAdd" :loading="submitting" @click="add">
      {{ t('grant.add') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.grant-add {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;

  &__subject {
    flex: 1 1 240px;
    max-width: 360px;
  }
}
</style>
