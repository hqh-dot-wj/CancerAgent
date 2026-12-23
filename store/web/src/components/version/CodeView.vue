<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import { revealInvisible } from '@/utils/invisible';
import { numberLines } from './lines';

/**
 * 带行号的纯文本（docs/design/store-v1.md 4.7）。包里的内容不受信，什么格式都不渲染。
 * 行号和正文各是一个文本节点，不逐行建元素：一个文件最多 8 MiB，可能有几十万行。
 */
const props = withDefaults(
  defineProps<{
    text: string;
    /** 要标出来并滚到的行，如检查报告指到的位置；0 是不标 */
    line?: number;
  }>(),
  { line: 0 },
);

/** 标出来的行上面留几行，看得到上下文 */
const LINES_ABOVE = 5;

const { t } = useI18n();
const scroller = ref<HTMLElement>();
const marker = ref<HTMLElement>();
const content = computed(() => revealInvisible(props.text));
const lines = computed(() => numberLines(content.value));
const marked = computed(() => (props.line <= lines.value.count ? props.line : 0));

function showMarked(): void {
  if (scroller.value && marker.value) {
    const { offsetTop, offsetHeight } = marker.value;
    scroller.value.scrollTop = offsetTop - offsetHeight * LINES_ABOVE;
  }
}

onMounted(showMarked);
// 从检查报告点过来时页签也在切，这一轮更新完了才量得出位置；只认标的行，换成全文时不用再滚一次
watch(marked, () => nextTick(showMarked));
</script>

<template>
  <EmptyState v-if="lines.count === 0" :text="t('files.empty')" />
  <div v-else ref="scroller" class="code-view" tabindex="0">
    <div class="code-view__body">
      <div
        v-if="marked > 0"
        ref="marker"
        class="code-view__marker"
        :style="{ '--line': marked - 1 }"
      />
      <pre class="code-view__numbers" aria-hidden="true">{{ lines.numbers }}</pre>
      <pre class="code-view__text">{{ content }}</pre>
    </div>
  </div>
</template>

<style scoped lang="scss">
.code-view {
  --line-height: 20px;
  --padding: 8px;

  overflow: auto;
  font-family: var(--ap-font-mono);
  font-size: 12.5px;
  line-height: var(--line-height);
  color: var(--ap-text-primary);

  &:focus-visible {
    outline: 2px solid var(--el-color-primary);
    outline-offset: -2px;
  }

  &__body {
    position: relative;
    display: flex;
    width: max-content;
    min-width: 100%;
    padding: var(--padding) 0;
  }

  &__marker {
    position: absolute;
    top: calc(var(--padding) + var(--line) * var(--line-height));
    right: 0;
    left: 0;
    height: var(--line-height);
    background: var(--ap-line-mark);
  }

  &__numbers,
  &__text {
    position: relative;
    margin: 0;
    font: inherit;
    white-space: pre;
  }

  &__numbers {
    flex: none;
    min-width: 48px;
    padding: 0 12px 0 16px;
    color: var(--ap-text-secondary);
    text-align: right;
    user-select: none;
  }

  &__text {
    padding-right: 16px;
    tab-size: 4;
  }
}
</style>
