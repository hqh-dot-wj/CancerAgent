<script setup lang="ts">
import { ElButton, ElTree, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getToolSkill, type ToolSkillOut } from '@/api/packages';
import type { ToolOut } from '@/api/tools';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { formatSize } from '@/views/knowledge/documents/documentFormat';
import { showStaleProblem, toolProblemText } from '../problems';
import { type FileNode, fileTree } from './fileTree';
import SkillFileDrawer from './SkillFileDrawer.vue';

/**
 * 技能的「说明」（store-v1.md 12.2）：SKILL.md 的头部字段和正文，下面是技能目录里的文件，文本文件点开看内容。
 * 正文是写给模型看的，要看到原样，按纯文本显示、不渲染 Markdown。换了版本跟着重新取，取不到时留着旧的。
 */
defineOptions({ name: 'ToolSkillTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const { t } = useI18n();
const skill = shallowRef<ToolSkillOut | null>(null);
const load = useLatestLoad({
  onError: (error) => skill.value && showStaleProblem(error, props.tool),
});
const opened = ref('');
const drawer = ref(false);

/** SKILL.md 头部里写了的字段，metadata 里的照原名列出 */
const facts = computed(() => {
  const { license, compatibility, allowed_tools: allowedTools, metadata } = skill.value ?? {};
  const known = [
    { label: t('toolPackage.skill.license'), value: license },
    { label: t('toolPackage.skill.compatibility'), value: compatibility },
    { label: t('toolPackage.skill.allowedTools'), value: allowedTools },
  ];
  const others = Object.entries(metadata ?? {}).map(([label, value]) => ({ label, value }));
  return [...known, ...others].filter((item) => item.value);
});
const tree = computed(() => fileTree(skill.value?.files ?? []));

function reload(): Promise<void> {
  const { id } = props.tool;
  return load.run(
    (signal) => getToolSkill(id, signal),
    (next) => {
      skill.value = next;
    },
  );
}

function isReadable(node: FileNode): boolean {
  return node.file?.is_text === true;
}

function open(node: FileNode): void {
  if (isReadable(node)) {
    opened.value = node.path;
    drawer.value = true;
  }
}

/** 树自己只管方向键：在聚焦的那一项上按 Enter、空格，等于点它一下 */
function press(event: KeyboardEvent): void {
  if (event.target instanceof HTMLElement) {
    event.target.click();
  }
}

watch(
  () => props.tool,
  () => void reload(),
  { immediate: true },
);
</script>

<template>
  <div v-loading="!skill && load.loading" class="skill-tab">
    <template v-if="skill">
      <section class="skill-tab__about">
        <h3 class="skill-tab__name">{{ skill.name }}</h3>
        <p class="skill-tab__description">{{ skill.description }}</p>
        <dl v-if="facts.length > 0" class="skill-tab__facts">
          <template v-for="fact in facts" :key="fact.label">
            <dt>{{ fact.label }}</dt>
            <dd>{{ fact.value }}</dd>
          </template>
        </dl>
      </section>
      <pre class="skill-tab__body">{{ skill.body }}</pre>
      <section class="skill-tab__files">
        <h3 class="skill-tab__heading">{{ t('toolPackage.skill.files') }}</h3>
        <ElTree
          class="skill-tab__tree"
          :data="tree"
          node-key="path"
          :props="{ label: 'name', children: 'children' }"
          :empty-text="t('toolPackage.skill.noFiles')"
          default-expand-all
          @node-click="open"
          @keydown.enter.space.prevent="press"
        >
          <template #default="{ data }">
            <span class="skill-tab__node" :class="{ 'is-readable': isReadable(data) }">
              <span class="skill-tab__file">{{ data.name }}</span>
              <template v-if="data.file">
                <span class="skill-tab__size">{{ formatSize(data.file.size) }}</span>
                <StatusTag v-if="!data.file.is_text" :label="t('toolPackage.skill.binary')" />
              </template>
            </span>
          </template>
        </ElTree>
      </section>
    </template>
    <EmptyState v-else-if="load.failed" :text="toolProblemText(load.error)">
      <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
    </EmptyState>
    <SkillFileDrawer v-model="drawer" :tool-id="tool.id" :path="opened" />
  </div>
</template>

<style scoped lang="scss">
.skill-tab {
  display: flex;
  flex-direction: column;
  gap: 20px;
  max-width: 880px;
  min-height: 160px;

  &__name,
  &__heading {
    margin: 0 0 8px;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
    color: var(--ap-text-primary);
  }

  &__description {
    margin: 0;
    font-size: 14px;
    line-height: 22px;
    color: var(--ap-text-primary);
  }

  &__facts {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 6px 24px;
    margin: 12px 0 0;
    font-size: 13px;
    line-height: 20px;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      min-width: 0;
      margin: 0;
      overflow-wrap: anywhere;
    }
  }

  &__body {
    max-height: 560px;
    padding: 16px 20px;
    margin: 0;
    overflow: auto;
    font-family: inherit;
    font-size: 14px;
    line-height: 1.7;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 8px;
  }

  &__node {
    display: inline-flex;
    gap: 8px;
    align-items: center;
    font-size: 13px;
    color: var(--ap-text-secondary);

    &.is-readable .skill-tab__file {
      color: var(--el-color-primary);
    }
  }

  &__file {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  &__size {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
