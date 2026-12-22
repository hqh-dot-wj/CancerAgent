import type { ModelCapability, ModelOut, ModelRouteOut } from '@/api/modelHub';

/**
 * 按目录配置判断模型、路由有没有某项能力，同后端 app/model_hub/routing/capabilities.py：
 * 只算启用的；看图（vision）还算上配置的视觉升级模型（调用时路由引擎第 0 层会升级过去）；
 * 路由看主模型。供应商此刻是否可用、驻留等级在调用时判断，这里不管。
 */

const VISION: ModelCapability = 'vision';

/** 判断能力用到的字段：完整列表的 ModelOut 和使用权列表的 UsableModelOut 都有 */
export type CapabilityModel = Pick<
  ModelOut,
  'id' | 'category' | 'status' | 'capabilities' | 'vision_upgrade_model_id'
>;
export type CapabilityRoute = Pick<ModelRouteOut, 'category' | 'primary_model_id'>;

function enabledWith(
  model: CapabilityModel | undefined,
  capability: ModelCapability,
  category: ModelOut['category'],
): boolean {
  return (
    model?.status === 'enabled' &&
    model.category === category &&
    model.capabilities.includes(capability)
  );
}

export function modelSupports(
  model: CapabilityModel,
  capability: ModelCapability,
  models: readonly CapabilityModel[],
): boolean {
  if (enabledWith(model, capability, model.category)) {
    return true;
  }
  const upgradeId = model.vision_upgrade_model_id;
  if (capability !== VISION || !upgradeId) {
    return false;
  }
  const upgrade = models.find((item) => item.id === upgradeId);
  return model.status === 'enabled' && enabledWith(upgrade, capability, model.category);
}

export function routeSupports(
  route: CapabilityRoute,
  capability: ModelCapability,
  models: readonly CapabilityModel[],
): boolean {
  const primary = models.find((item) => item.id === route.primary_model_id);
  return (
    primary !== undefined &&
    primary.category === route.category &&
    modelSupports(primary, capability, models)
  );
}
