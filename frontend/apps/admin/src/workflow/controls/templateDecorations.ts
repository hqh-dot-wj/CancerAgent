import { type Extension, StateEffect, StateField } from '@codemirror/state';
import { Decoration, type DecorationSet, EditorView, WidgetType } from '@codemirror/view';
import { parseTemplate } from '../dsl/template';

/**
 * 模板编辑器里的占位符标签（admin-agent-v1.md 第 4.5 节）：{{#节点 id.输出名#}} 显示成「节点名 / 输出名」，
 * 光标和删除把它当一个字符（原子范围）；不在候选里的标红，悬停显示原文。
 * 位置取 parseTemplate 的 from、to，识别规则和后端共用一条正则（dsl/template.ts）。
 * 模板不超过 20000 字符，文档或候选一变就整份重算，不做增量。
 */

/** 一个占位符的标签 */
export interface PlaceholderChip {
  readonly from: number;
  readonly to: number;
  /** 原文，悬停显示 */
  readonly raw: string;
  readonly namespace: string;
  readonly name: string;
  /** 「节点名 / 输出名」 */
  readonly label: string;
  /** 在候选里；不在的标红（节点或输出不存在、不在上游、类型不对、不可信） */
  readonly valid: boolean;
}

/** 怎么给占位符起名、判断能不能用：模板编辑器按图和候选给 */
export interface ChipResolver {
  label(namespace: string, name: string): string;
  valid(namespace: string, name: string): boolean;
}

export function placeholderChips(text: string, resolver: ChipResolver): PlaceholderChip[] {
  return parseTemplate(text).flatMap((segment) =>
    segment.kind === 'ref'
      ? [
          {
            from: segment.from,
            to: segment.to,
            raw: segment.raw,
            namespace: segment.namespace,
            name: segment.name,
            label: resolver.label(segment.namespace, segment.name),
            valid: resolver.valid(segment.namespace, segment.name),
          },
        ]
      : [],
  );
}

export const CHIP_CLASS = 'template-chip';
export const INVALID_CHIP_CLASS = 'is-invalid';

class ChipWidget extends WidgetType {
  constructor(readonly chip: PlaceholderChip) {
    super();
  }

  override eq(other: ChipWidget): boolean {
    const { chip } = other;
    return (
      chip.raw === this.chip.raw && chip.label === this.chip.label && chip.valid === this.chip.valid
    );
  }

  override toDOM(): HTMLElement {
    const element = document.createElement('span');
    element.className = this.chip.valid ? CHIP_CLASS : `${CHIP_CLASS} ${INVALID_CHIP_CLASS}`;
    element.textContent = this.chip.label;
    element.title = this.chip.raw;
    return element;
  }
}

/** 每个占位符换成一个标签；chips 按 from 排好（parseTemplate 给的就是原文顺序） */
export function chipDecorations(chips: readonly PlaceholderChip[]): DecorationSet {
  return Decoration.set(
    chips.map((chip) =>
      Decoration.replace({ widget: new ChipWidget(chip) }).range(chip.from, chip.to),
    ),
  );
}

/** 换一套命名和候选（图变了、换了节点）：标签跟着重算 */
export const setChipResolver = StateEffect.define<ChipResolver>();

interface ChipState {
  resolver: ChipResolver;
  decorations: DecorationSet;
}

function decorate(text: string, resolver: ChipResolver): ChipState {
  return { resolver, decorations: chipDecorations(placeholderChips(text, resolver)) };
}

/** 标签装饰，同时把标签登记成原子范围 */
export function placeholderChipsField(initial: ChipResolver): Extension {
  const field = StateField.define<ChipState>({
    create: (state) => decorate(state.doc.toString(), initial),
    update(value, tr) {
      const effect = tr.effects.findLast((item) => item.is(setChipResolver));
      if (!tr.docChanged && !effect) {
        return value;
      }
      return decorate(tr.newDoc.toString(), effect ? effect.value : value.resolver);
    },
    provide: (self) => [
      EditorView.decorations.from(self, (value) => value.decorations),
      EditorView.atomicRanges.of((view) => view.state.field(self).decorations),
    ],
  });
  return field;
}
