import type { SearchableSubjectType, SubjectOut, SubjectType } from '@/api/directory';

/** 全员主体的固定 id（后端 EVERYONE_SUBJECT_ID） */
export const EVERYONE_ID = '*';

/** 判断两个主体是否相同只看类型和 id */
export interface SubjectRef {
  subject_type: SubjectType;
  subject_id: string;
}

/** 后端各处返回的用户简要信息（UserBrief），如授权人、所有者 */
export interface UserBriefLike {
  id: string;
  username: string;
  display_name: string;
}

/** 主体的唯一键：列表 key、下拉选项的值、排除集合都用它 */
export function subjectKey(subject: SubjectRef): string {
  return `${subject.subject_type}:${subject.subject_id}`;
}

export function sameSubject(left: SubjectRef, right: SubjectRef): boolean {
  return subjectKey(left) === subjectKey(right);
}

export function everyoneSubject(name: string): SubjectOut {
  return { subject_type: 'everyone', subject_id: EVERYONE_ID, name, detail: null };
}

/** 把 UserBrief 转成主体，好用 SubjectLabel 显示（姓名 + 用户名） */
export function userBriefSubject(user: UserBriefLike): SubjectOut {
  return {
    subject_type: 'user',
    subject_id: user.id,
    name: user.display_name,
    detail: user.username,
  };
}

/** 只搜一类时交给后端按类型过滤，否则用户和部门一起搜 */
export function searchTypeOf(
  types: readonly SearchableSubjectType[],
): SearchableSubjectType | undefined {
  return types.length === 1 ? types[0] : undefined;
}

/** 关键词为空或包含在「全员」的名字里时，下拉里出现全员 */
export function everyoneMatches(name: string, keyword: string): boolean {
  const query = keyword.trim().toLocaleLowerCase();
  return query === '' || name.toLocaleLowerCase().includes(query);
}

export interface SubjectOptionsInput {
  found: readonly SubjectOut[];
  /** 已选中的主体：不在本次结果里也要留在选项中，下拉框才能显示它们的名字 */
  selected: readonly SubjectOut[];
  /** 不允许再选的主体键（如已经授权、已经是成员） */
  excluded: ReadonlySet<string>;
  /** 有权限授权给全员且关键词匹配时传入 */
  everyone?: SubjectOut;
}

/** 下拉选项：全员在最前，然后是搜索结果，最后补上不在结果里的已选主体；每个主体只出现一次 */
export function mergeSubjectOptions(input: SubjectOptionsInput): SubjectOut[] {
  const options = new Map<string, SubjectOut>();
  const candidates = [...(input.everyone ? [input.everyone] : []), ...input.found];
  for (const subject of candidates) {
    const key = subjectKey(subject);
    if (!input.excluded.has(key) && !options.has(key)) {
      options.set(key, subject);
    }
  }
  for (const subject of input.selected) {
    const key = subjectKey(subject);
    if (!options.has(key)) {
      options.set(key, subject);
    }
  }
  return [...options.values()];
}

/** 下拉框的值（单选为键或空串，多选为键数组）还原成主体；找不到的键丢弃 */
export function subjectsFromValue(
  value: string | readonly string[] | null | undefined,
  options: readonly SubjectOut[],
): SubjectOut[] {
  const keys = Array.isArray(value) ? value : value ? [value] : [];
  const byKey = new Map(options.map((option) => [subjectKey(option), option]));
  return keys.flatMap((key) => byKey.get(key) ?? []);
}
