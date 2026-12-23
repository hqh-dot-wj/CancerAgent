import type { RiskLevel } from '@/api/store';
import type { StatusTone } from '@/components/common/types';

/** 风险等级从低到高（docs/design/store-v1.md 3.6），筛选的选项也用它 */
export const RISK_LEVELS: readonly RiskLevel[] = ['L0', 'L1', 'L2', 'L3'];

/** 颜色和仓库网站的一致 */
export const RISK_TONES: Readonly<Record<RiskLevel, StatusTone>> = {
  L0: 'success',
  L1: 'primary',
  L2: 'warning',
  L3: 'danger',
};
