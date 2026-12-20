import { EMPTY_VALUE } from '@agent-platform/shared';

type Pattern = readonly [RegExp, string];

// 按顺序匹配：Edge、Opera 的 UA 里也有 Chrome，Chrome 的 UA 里也有 Safari
const BROWSERS: readonly Pattern[] = [
  [/Edg(?:e|A|iOS)?\//, 'Edge'],
  [/OPR\/|Opera/, 'Opera'],
  [/Firefox\/|FxiOS\//, 'Firefox'],
  [/Chrome\/|CriOS\//, 'Chrome'],
  [/Safari\//, 'Safari'],
];

// iOS 的 UA 里有「like Mac OS X」，Android 的 UA 里有 Linux
const SYSTEMS: readonly Pattern[] = [
  [/Windows/, 'Windows'],
  [/iPhone|iPad|iPod/, 'iOS'],
  [/Mac OS X|Macintosh/, 'macOS'],
  [/Android/, 'Android'],
  [/CrOS/, 'ChromeOS'],
  [/Linux/, 'Linux'],
];

const SEPARATOR = ' · ';

function firstMatch(userAgent: string, patterns: readonly Pattern[]): string | undefined {
  return patterns.find(([pattern]) => pattern.test(userAgent))?.[1];
}

/** 会话的设备列：从 User-Agent 认出浏览器和系统，如「Chrome · Windows」；认不出时原样返回 */
export function deviceLabel(userAgent: string | null | undefined): string {
  if (!userAgent) {
    return EMPTY_VALUE;
  }
  const parts = [firstMatch(userAgent, BROWSERS), firstMatch(userAgent, SYSTEMS)];
  const known = parts.filter((part): part is string => part !== undefined);
  return known.length > 0 ? known.join(SEPARATOR) : userAgent;
}
