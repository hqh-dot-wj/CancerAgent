import type { CheckResult, Finding, FindingLevel } from '@/api/types';
import type { StatusTone } from '@/components/common/types';

/** 检查报告怎么显示（docs/design/store-v1.md 4.6） */

export const LEVEL_TONES: Readonly<Record<FindingLevel, StatusTone>> = {
  error: 'danger',
  warning: 'warning',
  info: 'info',
};

export const RESULT_TONES: Readonly<Record<CheckResult, StatusTone>> = {
  passed: 'success',
  warning: 'warning',
  failed: 'danger',
  error: 'danger',
};

const LEVEL_ORDER: readonly FindingLevel[] = ['error', 'warning', 'info'];

/** 严重的在前，同一级别保持检查器给的顺序 */
export function sortFindings(findings: readonly Finding[]): Finding[] {
  return LEVEL_ORDER.flatMap((level) => findings.filter((item) => item.level === level));
}

const MANIFEST_POINTER = /^manifest\.json#.*$/s;

/** 问题在哪个文件：清单里的位置写成 manifest.json#/… ，打开的是 manifest.json */
export function findingFile(finding: Finding): string {
  return (finding.file ?? '').replace(MANIFEST_POINTER, 'manifest.json');
}
