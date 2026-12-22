import { useI18n } from 'vue-i18n';
import type { ModelCategory } from '@/api/modelHub';
import { billingUnitOf, type PriceField } from './pricing';

/** 英文单位名按复数取（「characters」）；中文没有复数，取到的是同一个词 */
const PLURAL = 2;

/**
 * 单价各项的标题，单位写在括号里：「输入（元/百万 Token）」「单价（元/页）」；
 * 计价步长不是 1 时写进单位：「单价（元/10000 字符）」。表单与详情共用。
 */
export function usePriceLabels() {
  const { t } = useI18n();

  function unitName(category: ModelCategory | '', count: number): string {
    const unit = billingUnitOf(category);
    return unit ? t(`models.billingUnit.${unit}`, count) : '';
  }

  function priceLabel(field: PriceField, category: ModelCategory | '', scale = 1): string {
    if (field !== 'unit') {
      return t(`models.list.pricing.${field}`);
    }
    const name = unitName(category, scale);
    return t('models.list.pricing.unit', { unit: scale === 1 ? name : `${scale} ${name}` });
  }

  function scaleLabel(category: ModelCategory | ''): string {
    return t('models.list.pricing.unitScale', { unit: unitName(category, PLURAL) });
  }

  return { priceLabel, scaleLabel };
}
