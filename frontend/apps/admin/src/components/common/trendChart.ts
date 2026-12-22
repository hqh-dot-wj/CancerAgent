/**
 * TrendChart.vue 的类型与几何计算（纯函数）。图在固定的 viewBox 里画，随容器宽度等比缩放。
 */

/** 画法：bar 柱状（一个点上多条序列并排），line 折线 */
export type TrendKind = 'bar' | 'line';

export interface TrendSeries {
  /** 图例与悬停提示里的名字 */
  name: string;
  /** 和 labels 一一对应；null 表示这一点没有值（柱子不画，折线断开）。按非负数画 */
  values: readonly (number | null)[];
}

export const VIEW_WIDTH = 720;
export const VIEW_HEIGHT = 240;

const PAD_TOP = 12;
const PAD_RIGHT = 12;
const PAD_BOTTOM = 28;
const PAD_LEFT = 64;
/** 纵轴大约分几格 */
const TICK_TARGET = 4;
/** 横轴最多显示几个刻度文字，点多时隔几个显示一个 */
const MAX_X_LABELS = 8;
/** 柱子组占每格宽度的比例 */
const BAR_SHARE = 0.6;
const TEN = 10;
const HALF_DECADE = 5;
/** 刻度值去掉浮点误差（0.1 * 3 = 0.30000000000000004）时保留的有效数字 */
const TICK_PRECISION = 12;

export const PLOT = {
  left: PAD_LEFT,
  top: PAD_TOP,
  right: VIEW_WIDTH - PAD_RIGHT,
  bottom: VIEW_HEIGHT - PAD_BOTTOM,
};

const PLOT_WIDTH = PLOT.right - PLOT.left;
const PLOT_HEIGHT = PLOT.bottom - PLOT.top;

/** 序列颜色，按序列顺序循环取 */
const SERIES_COLORS = [
  'var(--el-color-primary)',
  'var(--el-color-success)',
  'var(--el-color-warning)',
  'var(--el-color-danger)',
  'var(--el-color-info)',
];

export function seriesColor(index: number): string {
  return SERIES_COLORS[index % SERIES_COLORS.length] ?? '';
}

/** 1、2、5 × 10ⁿ 里不小于 raw 的最小值 */
function niceStep(raw: number): number {
  const magnitude = TEN ** Math.floor(Math.log10(raw));
  const ratio = raw / magnitude;
  if (ratio <= 1) {
    return magnitude;
  }
  if (ratio <= 2) {
    return 2 * magnitude;
  }
  return (ratio <= HALF_DECADE ? HALF_DECADE : TEN) * magnitude;
}

/** 纵轴刻度：从 0 起、步长取整，最后一个刻度不小于最大值；全是 0 或没有值时为 0、1 */
export function yTicks(series: readonly TrendSeries[]): number[] {
  const values = series.flatMap((item) => item.values.filter((value) => value !== null));
  const max = Math.max(0, ...values);
  const top = max > 0 ? max : 1;
  const step = niceStep(top / TICK_TARGET);
  const count = Math.ceil(top / step);
  return Array.from({ length: count + 1 }, (_, index) =>
    Number((index * step).toPrecision(TICK_PRECISION)),
  );
}

/** 要显示刻度文字的点：点多时隔几个显示一个，最多 MAX_X_LABELS 个 */
export function xLabelIndexes(count: number): number[] {
  const every = Math.max(1, Math.ceil(count / MAX_X_LABELS));
  return Array.from({ length: count }, (_, index) => index).filter((index) => index % every === 0);
}

export interface Scale {
  /** 每个点占的宽度 */
  slot: number;
  /** 第 index 个点的中心横坐标 */
  x(index: number): number;
  /** 数值的纵坐标 */
  y(value: number): number;
}

export function createScale(count: number, top: number): Scale {
  const slot = PLOT_WIDTH / Math.max(count, 1);
  const ceiling = top > 0 ? top : 1;
  return {
    slot,
    x: (index) => PLOT.left + slot * index + slot / 2,
    y: (value) => PLOT.bottom - (Math.max(value, 0) / ceiling) * PLOT_HEIGHT,
  };
}

export interface BarRect {
  key: string;
  index: number;
  x: number;
  y: number;
  width: number;
  height: number;
  color: string;
}

/** 柱子：每个点上各序列并排，没有值的不画 */
export function barRects(series: readonly TrendSeries[], scale: Scale): BarRect[] {
  const group = scale.slot * BAR_SHARE;
  const width = group / Math.max(series.length, 1);
  return series.flatMap((item, seriesIndex) =>
    item.values.flatMap((value, index) => {
      if (value === null) {
        return [];
      }
      const y = scale.y(value);
      const x = scale.x(index) - group / 2 + seriesIndex * width;
      const color = seriesColor(seriesIndex);
      return [
        { key: `${seriesIndex}-${index}`, index, x, y, width, height: PLOT.bottom - y, color },
      ];
    }),
  );
}

/** 折线的 path：遇到没有值的点断开，下一段从新的 M 开始 */
export function linePath(values: readonly (number | null)[], scale: Scale): string {
  let started = false;
  const parts: string[] = [];
  values.forEach((value, index) => {
    if (value === null) {
      started = false;
      return;
    }
    parts.push(`${started ? 'L' : 'M'}${scale.x(index)},${scale.y(value)}`);
    started = true;
  });
  return parts.join(' ');
}

/** 没有点，或者所有点都没有值 */
export function isEmptyTrend(labels: readonly string[], series: readonly TrendSeries[]): boolean {
  return labels.length === 0 || series.every((item) => item.values.every((v) => v === null));
}
