/**
 * 审计日志组件。AuditList 可嵌到资源详情页的「审计」页签：
 * <AuditList :fixed="{ resource_type: 'agent', resource_id: agent.id }" />
 */
export { default as AuditList } from './AuditList.vue';
export { AUDIT_ACTIONS, AUDIT_CATEGORIES, AUDIT_RESOURCE_TYPES, categoryOf } from './catalog';
export {
  actionLabel,
  categoryLabel,
  resourceTypeLabel,
  type AuditFixedFilters,
  type Translator,
} from './format';
