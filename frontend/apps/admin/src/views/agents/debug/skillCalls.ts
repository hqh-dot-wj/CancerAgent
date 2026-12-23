import type { SkillCallState } from '@agent-platform/chat-ui';
import { type Json, numberOf, recordOf, stringOf, textOf } from './detailJson';

/**
 * 工具调用里技能的部分（store-v1.md 10.4、12.4）：detail.tool_calls[].skill，激活说明、读文件、运行脚本。
 * 键总是齐的，用不上的是 null；写进工作区的文件只记名字。还在跑的节点用事件流归并出的，
 * 只有做的是什么、技能名、路径和脚本名。
 */

export type ChangeKind = 'added' | 'modified' | 'deleted';

/** 脚本跑完以后工作区里变了的文件 */
export interface WorkspaceChange {
  readonly kind: ChangeKind;
  readonly path: string;
  /** 字节 */
  readonly size: number;
}

/** 标准输出、标准错误；截掉过的 truncated 为真 */
export interface OutputStreams {
  readonly stdout: string;
  readonly stderr: string;
  readonly stdoutTruncated: boolean;
  readonly stderrTruncated: boolean;
}

export interface SkillCallView extends SkillCallState, OutputStreams {
  /** 命令行参数；没有给、模型给的不合要求时为 null */
  readonly args: readonly string[] | null;
  readonly argsTruncated: boolean;
  /** 写进工作区的文件名 */
  readonly files: readonly string[] | null;
  /** 脚本跑完了才有：等确认、被拒绝、没能跑起来时为 null */
  readonly exitCode: number | null;
  readonly changes: readonly WorkspaceChange[];
  readonly changesTruncated: boolean;
}

const ACTIONS: readonly SkillCallState['action'][] = ['activate', 'read', 'run'];
const CHANGE_KINDS: readonly ChangeKind[] = ['added', 'modified', 'deleted'];

const NO_RESULT: Omit<SkillCallView, keyof SkillCallState> = {
  args: null,
  argsTruncated: false,
  files: null,
  exitCode: null,
  stdout: '',
  stderr: '',
  stdoutTruncated: false,
  stderrTruncated: false,
  changes: [],
  changesTruncated: false,
};

function textsOf(value: unknown): readonly string[] | null {
  return Array.isArray(value) && value.every((item) => typeof item === 'string') ? value : null;
}

export function streamsOf(source: Json): OutputStreams {
  return {
    stdout: stringOf(source.stdout),
    stderr: stringOf(source.stderr),
    stdoutTruncated: source.stdout_truncated === true,
    stderrTruncated: source.stderr_truncated === true,
  };
}

function changeOf(value: unknown): WorkspaceChange[] {
  const change = recordOf(value);
  const kind = CHANGE_KINDS.find((item) => item === change?.kind);
  const path = textOf(change?.path);
  return kind && path ? [{ kind, path, size: numberOf(change?.size) ?? 0 }] : [];
}

/** 步骤详情里的 skill；不是技能的调用、认不出来的为 null，照普通的调用显示 */
export function skillCallOf(value: unknown): SkillCallView | null {
  const skill = recordOf(value);
  const action = ACTIONS.find((item) => item === skill?.action);
  if (!skill || !action) {
    return null;
  }
  return {
    action,
    name: stringOf(skill.name),
    path: textOf(skill.path),
    script: textOf(skill.script),
    args: textsOf(skill.args),
    argsTruncated: skill.args_truncated === true,
    files: textsOf(skill.files),
    exitCode: numberOf(skill.exit_code),
    ...streamsOf(skill),
    changes: Array.isArray(skill.changes) ? skill.changes.flatMap(changeOf) : [],
    changesTruncated: skill.changes_truncated === true,
  };
}

/** 事件流归并出的 */
export function liveSkillCall(skill: SkillCallState | null): SkillCallView | null {
  return skill ? { ...NO_RESULT, ...skill } : null;
}

/** 参数里已经写出来的几项：技能名、路径、脚本名在标题行，args、files 各占一栏 */
function shownKeys(skill: SkillCallView): ReadonlySet<string> {
  const shown = {
    skill: skill.name,
    path: skill.path,
    script: skill.script,
    args: skill.args,
    files: skill.files,
  };
  return new Set(Object.entries(shown).flatMap(([key, value]) => (value ? [key] : [])));
}

/**
 * 还要不要列「参数」的原文：各项都写出来了就不要（为 null）。模型给的不合要求、有认不出来的项时要看原文，
 * 事件流里没有 args、files，也看原文。参数是字符串时，要么太长只剩截断的文本（args、files 认得出来），
 * 要么是模型给的、不成对象的原文。
 */
export function unshownArguments(skill: SkillCallView, raw: unknown): unknown {
  const given = recordOf(raw);
  if (!given) {
    return skill.args || skill.files ? null : raw;
  }
  const shown = shownKeys(skill);
  return Object.keys(given).every((key) => shown.has(key)) ? null : raw;
}

/** 脚本的结果已经按退出码、标准输出等列出来了；「结果」是同样的内容拼成的一段文字 */
export function resultShown(skill: SkillCallView): boolean {
  return skill.exitCode !== null;
}
