<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from './EmptyState.vue';
import {
  barRects,
  createScale,
  isEmptyTrend,
  linePath,
  PLOT,
  seriesColor,
  type TrendKind,
  type TrendSeries,
  VIEW_HEIGHT,
  VIEW_WIDTH,
  xLabelIndexes,
  yTicks,
} from './trendChart';

/**
 * 趋势图（纯 SVG）：单序列柱状（用量按日）或多序列折线（评测指标）。
 * 只有一条序列时不出图例；没有点、或所有点都没有值时显示空态。
 * 纵轴刻度和悬停提示里的数值都经调用方的 format（刻度可另给 formatTick），横轴文字由调用方格式化好。
 * @example
 * <TrendChart :labels="['12-19', '12-20']" :series="[{ name: '调用次数', values: [3, 8] }]" :format="formatCount" />
 * <TrendChart kind="line" :labels="times" :series="[recall, mrr]" :format="formatRatio" />
 */
const props = withDefaults(
  defineProps<{
    /** 横轴各点的文字 */
    labels: readonly string[];
    series: readonly TrendSeries[];
    kind?: TrendKind;
    /** 悬停提示里的数值；默认 String */
    format?: (value: number) => string;
    /** 纵轴刻度；默认同 format */
    formatTick?: (value: number) => string;
    /** 悬停提示的标题（如完整时间）；默认用 labels */
    titles?: readonly string[];
    /** 空态文案，如「暂无调用」；默认「暂无数据」 */
    emptyText?: string;
  }>(),
  {
    kind: 'bar',
    format: (value: number) => String(value),
    formatTick: undefined,
    titles: undefined,
    emptyText: '',
  },
);

/** 纵轴文字离绘图区的距离 */
const TICK_GAP = 8;
/** 横轴文字基线离底边的距离 */
const X_LABEL_BASELINE = 8;
const POINT_RADIUS = 3;
const PERCENT = 100;
/** 悬停点在左右四分之一以内时，提示框贴边对齐，免得超出图框 */
const EDGE_SHARE = 0.25;

const { t } = useI18n();
const hovered = ref(-1);

const empty = computed(() => isEmptyTrend(props.labels, props.series));
const ticks = computed(() => yTicks(props.series));
const scale = computed(() => createScale(props.labels.length, ticks.value.at(-1) ?? 1));
const tickText = computed(() => props.formatTick ?? props.format);
const ariaLabel = computed(() => props.series.map((item) => item.name).join(' / '));

const tickMarks = computed(() =>
  ticks.value.map((value) => ({ value, y: scale.value.y(value), text: tickText.value(value) })),
);
const xLabels = computed(() =>
  xLabelIndexes(props.labels.length).map((index) => ({
    index,
    x: scale.value.x(index),
    text: props.labels[index] ?? '',
  })),
);
const bars = computed(() => (props.kind === 'bar' ? barRects(props.series, scale.value) : []));
const lines = computed(() =>
  props.kind !== 'line'
    ? []
    : props.series.map((item, index) => ({
        key: `${index}-${item.name}`,
        d: linePath(item.values, scale.value),
        color: seriesColor(index),
        points: item.values.flatMap((value, at) =>
          value === null ? [] : [{ at, cx: scale.value.x(at), cy: scale.value.y(value) }],
        ),
      })),
);
const hitAreas = computed(() =>
  props.labels.map((_, index) => ({ index, x: scale.value.x(index) - scale.value.slot / 2 })),
);
const guideX = computed(() =>
  props.kind === 'line' && hovered.value >= 0 ? scale.value.x(hovered.value) : null,
);

function valueText(value: number | null | undefined): string {
  return value === null || value === undefined ? EMPTY_VALUE : props.format(value);
}

function alignOf(ratio: number): string {
  if (ratio < EDGE_SHARE) {
    return 'start';
  }
  return ratio > 1 - EDGE_SHARE ? 'end' : 'center';
}

const tooltip = computed(() => {
  const index = hovered.value;
  if (index < 0 || index >= props.labels.length) {
    return null;
  }
  const ratio = scale.value.x(index) / VIEW_WIDTH;
  return {
    left: `${ratio * PERCENT}%`,
    align: alignOf(ratio),
    title: props.titles?.[index] ?? props.labels[index] ?? '',
    rows: props.series.map((item, seriesIndex) => ({
      key: `${seriesIndex}-${item.name}`,
      name: item.name,
      color: seriesColor(seriesIndex),
      value: valueText(item.values[index]),
    })),
  };
});
</script>

<template>
  <div class="trend-chart">
    <EmptyState v-if="empty" :text="emptyText || t('common.empty')" />
    <template v-else>
      <ul v-if="series.length > 1" class="trend-chart__legend">
        <li v-for="(item, index) in series" :key="`${index}-${item.name}`">
          <span class="trend-chart__swatch" :style="{ background: seriesColor(index) }" />
          {{ item.name }}
        </li>
      </ul>
      <div class="trend-chart__canvas" @mouseleave="hovered = -1">
        <svg
          class="trend-chart__svg"
          :viewBox="`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`"
          role="img"
          :aria-label="ariaLabel"
        >
          <g v-for="tick in tickMarks" :key="tick.value">
            <line
              class="trend-chart__grid"
              :x1="PLOT.left"
              :x2="PLOT.right"
              :y1="tick.y"
              :y2="tick.y"
            />
            <text
              class="trend-chart__tick trend-chart__tick--y"
              :x="PLOT.left - TICK_GAP"
              :y="tick.y"
              text-anchor="end"
              dominant-baseline="middle"
            >
              {{ tick.text }}
            </text>
          </g>
          <text
            v-for="label in xLabels"
            :key="label.index"
            class="trend-chart__tick trend-chart__tick--x"
            :x="label.x"
            :y="VIEW_HEIGHT - X_LABEL_BASELINE"
            text-anchor="middle"
          >
            {{ label.text }}
          </text>
          <rect
            v-for="bar in bars"
            :key="bar.key"
            class="trend-chart__bar"
            :class="{ 'is-active': bar.index === hovered }"
            :x="bar.x"
            :y="bar.y"
            :width="bar.width"
            :height="bar.height"
            :fill="bar.color"
          />
          <line
            v-if="guideX !== null"
            class="trend-chart__guide"
            :x1="guideX"
            :x2="guideX"
            :y1="PLOT.top"
            :y2="PLOT.bottom"
          />
          <g v-for="line in lines" :key="line.key" :stroke="line.color">
            <path class="trend-chart__line" :d="line.d" />
            <circle
              v-for="point in line.points"
              :key="point.at"
              class="trend-chart__point"
              :cx="point.cx"
              :cy="point.cy"
              :r="POINT_RADIUS"
              :fill="line.color"
            />
          </g>
          <rect
            v-for="area in hitAreas"
            :key="area.index"
            class="trend-chart__hit"
            :x="area.x"
            :y="PLOT.top"
            :width="scale.slot"
            :height="PLOT.bottom - PLOT.top"
            @mouseenter="hovered = area.index"
          />
        </svg>
        <div
          v-if="tooltip"
          class="trend-chart__tooltip"
          :class="`is-${tooltip.align}`"
          :style="{ left: tooltip.left }"
        >
          <p class="trend-chart__tooltip-title">{{ tooltip.title }}</p>
          <p v-for="row in tooltip.rows" :key="row.key" class="trend-chart__tooltip-row">
            <span class="trend-chart__swatch" :style="{ background: row.color }" />
            <span>{{ row.name }}</span>
            <span class="trend-chart__tooltip-value">{{ row.value }}</span>
          </p>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped lang="scss">
.trend-chart {
  &__legend {
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    justify-content: flex-end;
    padding: 0;
    margin: 0 0 8px;
    font-size: 12px;
    color: var(--ap-text-secondary);
    list-style: none;

    li {
      display: inline-flex;
      gap: 6px;
      align-items: center;
    }
  }

  &__swatch {
    display: inline-block;
    flex: none;
    width: 8px;
    height: 8px;
    border-radius: 2px;
  }

  &__canvas {
    position: relative;
  }

  &__svg {
    display: block;
    width: 100%;
    height: auto;
    overflow: visible;
  }

  &__grid {
    stroke: var(--el-border-color-lighter);
    stroke-width: 1;
  }

  &__tick {
    font-size: 12px;
    fill: var(--ap-text-secondary);
  }

  &__bar {
    opacity: 0.85;
    transition: opacity 0.15s;

    &.is-active {
      opacity: 1;
    }
  }

  &__guide {
    stroke: var(--el-border-color);
    stroke-dasharray: 4 4;
  }

  &__line {
    fill: none;
    stroke-width: 2;
    stroke-linejoin: round;
  }

  &__point {
    stroke: var(--el-bg-color);
    stroke-width: 1;
  }

  &__hit {
    cursor: default;
    fill: transparent;
  }

  &__tooltip {
    position: absolute;
    top: 0;
    z-index: 1;
    min-width: 120px;
    padding: 8px 10px;
    font-size: 12px;
    line-height: 1.6;
    color: var(--ap-text-primary);
    white-space: nowrap;
    pointer-events: none;
    background: var(--el-bg-color-overlay);
    border: 1px solid var(--el-border-color-light);
    border-radius: 4px;
    box-shadow: var(--el-box-shadow-light);

    &.is-center {
      transform: translateX(-50%);
    }

    &.is-end {
      transform: translateX(-100%);
    }
  }

  &__tooltip-title,
  &__tooltip-row {
    margin: 0;
  }

  &__tooltip-title {
    color: var(--ap-text-secondary);
  }

  &__tooltip-row {
    display: flex;
    gap: 6px;
    align-items: center;
  }

  &__tooltip-value {
    margin-left: auto;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }
}
</style>
