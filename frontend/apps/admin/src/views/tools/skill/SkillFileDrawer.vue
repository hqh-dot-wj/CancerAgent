<script setup lang="ts">
import { ElButton, ElDrawer, vLoading } from 'element-plus';
import { shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getSkillFile, type SkillFileContentOut } from '@/api/packages';
import EmptyState from '@/components/common/EmptyState.vue';
import PlainText from '@/components/common/PlainText.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { toolProblemText } from '../problems';

/** 技能目录里一个文本文件的内容，按纯文本显示（store-v1.md 12.2）；太长的后端截断，标「已截断」 */
defineOptions({ name: 'SkillFileDrawer' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  toolId: string;
  path: string;
}>();

const { t } = useI18n();
const content = shallowRef<SkillFileContentOut | null>(null);
const load = useLatestLoad();

function reload(): Promise<void> {
  content.value = null;
  const { toolId, path } = props;
  if (!visible.value || path === '') {
    return Promise.resolve();
  }
  return load.run(
    (signal) => getSkillFile(toolId, path, signal),
    (next) => {
      content.value = next;
    },
  );
}

watch([visible, () => props.path], () => void reload(), { immediate: true });
</script>

<template>
  <ElDrawer v-model="visible" size="720px" append-to-body>
    <template #header="{ titleId }">
      <div class="skill-file__header">
        <h2 :id="titleId" class="skill-file__path">{{ path }}</h2>
        <StatusTag
          v-if="content?.truncated"
          tone="warning"
          :label="t('toolPackage.skill.truncated')"
        />
      </div>
    </template>
    <div v-loading="load.loading" class="skill-file">
      <EmptyState v-if="load.failed" :text="toolProblemText(load.error)">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <pre
        v-else-if="content"
        class="skill-file__text"
      ><PlainText :text="content.text ?? ''" /></pre>
    </div>
  </ElDrawer>
</template>

<style scoped lang="scss">
.skill-file {
  min-height: 160px;

  &__header {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__path {
    margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 15px;
    font-weight: 600;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__text {
    margin: 0;

    // 脚本的注释常是中文：等宽字体里没有汉字，不指定的话会落到宋体
    font-family:
      ui-monospace, SFMono-Regular, Menlo, Consolas, 'PingFang SC', 'Microsoft YaHei', monospace;
    font-size: 13px;
    line-height: 1.6;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }
}
</style>
