/**
 * 资源授权面板的纯函数：确认框要写哪些风险、级别下拉的选项、选人时要排除谁。
 * 能不能改、能不能删、能授哪些级别都由后端按设计 2.4 算好（editable、removable、grantable_levels），
 * 这里不重复判断权限，只决定提示。
 */

import type { GrantLevel, GrantListOut, GrantOut } from '@/api/grants';
import type { SubjectRef } from '@/components/iam';

/**
 * 确认框里的一句风险提示（文案 grant.risks.<key>，占位 {level}、{name}）：
 * - everyoneGets：授给全员、改全员那行的级别；
 * - everyoneLoses / subjectLoses：移除一行时被移除的是谁；
 * - selfMayLose：动的是本人或全员那行（全员必然包含自己）；
 * - groupMayLose：动的是部门那行。前端拿不到自己所在的部门（含上级），一律按「可能包含自己」提示。
 */
export type GrantRiskKey =
  'everyoneGets' | 'everyoneLoses' | 'subjectLoses' | 'selfMayLose' | 'groupMayLose';

export interface GrantRisk {
  key: GrantRiskKey;
  level?: GrantLevel;
}

type GrantRow = Pick<GrantOut, 'subject' | 'level'>;

/** 去掉或降低这一行时，当前登录人可能因此失去访问吗 */
function lossRisk(subject: SubjectRef, myUserId: string | undefined): GrantRisk | undefined {
  if (subject.subject_type === 'everyone') {
    return { key: 'selfMayLose' };
  }
  if (subject.subject_type === 'group') {
    return { key: 'groupMayLose' };
  }
  return subject.subject_id === myUserId ? { key: 'selfMayLose' } : undefined;
}

/** 新增授权：只有授给全员要确认 */
export function addRisks(subject: SubjectRef, level: GrantLevel): GrantRisk[] {
  return subject.subject_type === 'everyone' ? [{ key: 'everyoneGets', level }] : [];
}

/** 改级别：全员那行总要确认；下调本人、部门、全员的行要提示可能失去访问；其余不确认 */
export function levelChangeRisks(
  row: GrantRow,
  to: GrantLevel,
  myUserId: string | undefined,
): GrantRisk[] {
  const risks: GrantRisk[] = [];
  if (row.subject.subject_type === 'everyone') {
    risks.push({ key: 'everyoneGets', level: to });
  }
  const loss = to < row.level ? lossRisk(row.subject, myUserId) : undefined;
  return loss ? [...risks, loss] : risks;
}

/** 移除总要确认：写清谁失去这条授权；涉及自己时再提示可能失去访问 */
export function removeRisks(row: GrantRow, myUserId: string | undefined): GrantRisk[] {
  const loss = lossRisk(row.subject, myUserId);
  if (row.subject.subject_type === 'user' && loss) {
    return [loss];
  }
  const base: GrantRisk = {
    key: row.subject.subject_type === 'everyone' ? 'everyoneLoses' : 'subjectLoses',
    level: row.level,
  };
  return loss ? [base, loss] : [base];
}

const FULL_WIDTH_END = /[。！？]$/;

/** 拼接几句提示：中文句号后直接接，其他语言用空格隔开 */
export function joinSentences(sentences: readonly string[]): string {
  return sentences.reduce((text, sentence) => {
    if (!text) {
      return sentence;
    }
    return FULL_WIDTH_END.test(text) ? `${text}${sentence}` : `${text} ${sentence}`;
  }, '');
}

export interface LevelOption {
  value: GrantLevel;
  /** 当前值不在可授范围内时仍列出来显示，但不能选 */
  disabled: boolean;
}

/** 级别下拉：可授级别从低到高；当前级别不在其中时补一个不可选的选项，好显示它的名字 */
export function levelOptions(
  levels: readonly GrantLevel[],
  current: GrantLevel | undefined,
): LevelOption[] {
  const values = new Set(levels);
  const options: LevelOption[] = [...values].map((value) => ({ value, disabled: false }));
  if (current !== undefined && !values.has(current)) {
    options.push({ value: current, disabled: true });
  }
  return options.sort((left, right) => left.value - right.value);
}

/** 新增时默认选最低的可授级别（最小权限） */
export function lowestLevel(levels: readonly GrantLevel[]): GrantLevel | undefined {
  return levels.length > 0 ? (Math.min(...levels) as GrantLevel) : undefined;
}

/** 选人时排除已有授权的主体和所有者（不能授权给所有者本人） */
export function grantExclusions(data: Pick<GrantListOut, 'items' | 'owner'>): SubjectRef[] {
  const subjects: SubjectRef[] = data.items.map((item) => ({
    subject_type: item.subject.subject_type,
    subject_id: item.subject.subject_id,
  }));
  return data.owner ? [...subjects, { subject_type: 'user', subject_id: data.owner.id }] : subjects;
}
