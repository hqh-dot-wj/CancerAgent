/**
 * 审计日志的类别、动作、资源类型清单（与后端写入审计的地方一一对应，见 docs/design/iam-v1.md 第 4 节）。
 *
 * 文案放 locales/audit/：
 * - 类别：audit.categories.<category>；资源类型：audit.resourceTypes.<type>；
 * - 动作 code 本身带点，文案按点嵌套成 YAML（audit.actions.iam.user.create → actions: iam: user: create）。
 *   没有文案的动作（后端新加了、前端还没跟上）显示原始 code，见 format.ts 的 actionLabel。
 * catalog.test.ts 保证清单与中英文文案一一对应。
 */

/** 类别 = 动作的第一段 */
export const AUDIT_CATEGORIES = [
  'auth',
  'iam',
  'authz',
  'audit',
  'model_hub',
  'knowledge',
  'agent',
  'runtime',
] as const;

export type AuditCategory = (typeof AUDIT_CATEGORIES)[number];

export const AUDIT_ACTIONS: Readonly<Record<AuditCategory, readonly string[]>> = {
  auth: ['auth.login', 'auth.logout', 'auth.password.change'],
  iam: [
    'iam.user.create',
    'iam.user.update',
    'iam.user.disable',
    'iam.user.enable',
    'iam.user.unlock',
    'iam.user.reset_password',
    'iam.user.delete',
    'iam.session.revoke',
    'iam.group.create',
    'iam.group.update',
    'iam.group.move',
    'iam.group.delete',
    'iam.group.member.add',
    'iam.group.member.remove',
    'iam.role.create',
    'iam.role.update',
    'iam.role.delete',
    'iam.role.bind',
    'iam.role.unbind',
    'iam.grant.set',
    'iam.grant.remove',
    'iam.resource.transfer',
    'iam.bootstrap.super_admin',
  ],
  authz: ['authz.denied'],
  audit: ['audit.log.export'],
  model_hub: [
    'model_hub.provider.create',
    'model_hub.provider.update',
    'model_hub.provider.disable',
    'model_hub.provider.enable',
    'model_hub.provider.delete',
    'model_hub.credential.add',
    'model_hub.credential.update',
    'model_hub.credential.disable',
    'model_hub.credential.enable',
    'model_hub.credential.rotate',
    'model_hub.credential.test',
    'model_hub.credential.delete',
    'model_hub.endpoint.add',
    'model_hub.endpoint.update',
    'model_hub.endpoint.disable',
    'model_hub.endpoint.enable',
    'model_hub.endpoint.check',
    'model_hub.endpoint.delete',
    'model_hub.model.create',
    'model_hub.model.update',
    'model_hub.model.disable',
    'model_hub.model.enable',
    'model_hub.model.delete',
    'model_hub.model.test',
    'model_hub.embedding_space.create',
    'model_hub.route.create',
    'model_hub.route.update',
    'model_hub.route.disable',
    'model_hub.route.enable',
    'model_hub.route.delete',
    'model_hub.route.test',
  ],
  knowledge: [
    'knowledge.base.create',
    'knowledge.base.update',
    'knowledge.base.delete',
    'knowledge.base.reindex',
    'knowledge.document.upload',
    'knowledge.document.complete',
    'knowledge.document.update',
    'knowledge.document.import_faq',
    'knowledge.document.import_web',
    'knowledge.document.refresh_web',
    'knowledge.document.retry',
    'knowledge.document.reindex',
    'knowledge.document.enable',
    'knowledge.document.disable',
    'knowledge.document.delete',
    'knowledge.document.batch',
    'knowledge.document.download',
    'knowledge.paragraph.create',
    'knowledge.paragraph.update',
    'knowledge.paragraph.enable',
    'knowledge.paragraph.disable',
    'knowledge.paragraph.delete',
    'knowledge.paragraph.question.add',
    'knowledge.paragraph.question.remove',
    'knowledge.term.add',
    'knowledge.term.update',
    'knowledge.term.remove',
    'knowledge.eval_case.create',
    'knowledge.eval_case.batch_create',
    'knowledge.eval_case.update',
    'knowledge.eval_case.delete',
    'knowledge.eval.run',
    'knowledge.missed_query.record',
    'knowledge.missed_query.update',
    'knowledge.missed_query.delete',
    'knowledge.space_migration.start',
    'knowledge.space_migration.switch',
    'knowledge.space_migration.rollback',
    'knowledge.space_migration.retire',
    'knowledge.space_migration.cancel',
    'knowledge.space_migration.retry',
  ],
  agent: [
    'agent.create',
    'agent.update',
    'agent.delete',
    'agent.publish',
    'agent.rollback',
    'agent.draft.restore',
  ],
  // 用户在运行中途确认工具调用、提交人工输入（M2.3 起才有）
  runtime: ['runtime.confirmation', 'runtime.human_input'],
};

/** 审计行 resource_type 的取值：账号类、可授权资源、模型中心的配置对象 */
export const AUDIT_RESOURCE_TYPES = [
  'user',
  'group',
  'role',
  'knowledge_base',
  'agent',
  'tool',
  'model',
  'provider',
  'provider_credential',
  'provider_endpoint',
  'model_route',
  'embedding_space',
] as const;

/** 动作所属的类别（第一段） */
export function categoryOf(action: string): string {
  return action.split('.', 1)[0] ?? action;
}
