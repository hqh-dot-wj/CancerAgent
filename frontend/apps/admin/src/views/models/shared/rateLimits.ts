/**
 * 供应商与模型共用的限流项：每分钟请求数（rpm）和突发上限（burst），都可以留空。
 * 范围同后端 app/model_hub/schemas.py 的 RateLimits。
 */

/** 突发量上限：后端 MAX_RATE_LIMIT_BURST */
export const BURST_MAX = 1000;

/** 只带填了的项；供应商都没填时后端用预设的默认限流，模型都没填时不单独限流 */
export function rateLimitsOf(rpm: number | null, burst: number | null): Record<string, number> {
  const limits: Record<string, number> = {};
  if (rpm !== null) {
    limits.rpm = rpm;
  }
  if (burst !== null) {
    limits.burst = burst;
  }
  return limits;
}
