import { describe, expect, it } from 'vitest';
import { problemMessage } from '@/api/problem';
import { i18n } from '@/plugins/i18n';
import { problem } from './fixtures';

const CONFLICT = 409;
const NOT_FOUND = 404;

/** 模型中心新增的错误码：中英文都有文案，不落到后端的 title 上 */
const CODES: [string, number, string][] = [
  ['MODEL_SPACE_NAME_CONFLICT', CONFLICT, '已有同名的向量空间'],
  ['MODEL_NAME_CONFLICT', CONFLICT, '这个供应商下已有同名模型'],
  ['MODEL_ROUTE_ALIAS_CONFLICT', CONFLICT, '别名已被使用'],
  ['MODEL_UPGRADE_TARGET_INVALID', 400, '升级模型要是启用的对话模型，视觉升级还要有视觉能力'],
  ['MODEL_ROUTE_CATEGORY_UNSUPPORTED', 400, '这个类别不能建路由'],
  ['MODEL_AUTH_TYPE_UNSUPPORTED', 400, '不支持这种鉴权方式'],
  ['MODEL_CUSTOM_HEADERS_REQUIRED', 400, '自定义请求头鉴权至少要有一个请求头'],
  ['MODEL_HUB_RESOURCE_IN_USE', CONFLICT, '还在被引用，不能删除'],
  ['MODEL_HUB_FIELD_LOCKED', CONFLICT, '已被向量空间使用，不能改维度'],
  ['CREDENTIAL_NOT_FOUND', NOT_FOUND, '凭据不存在'],
  ['ENDPOINT_NOT_FOUND', NOT_FOUND, '节点不存在'],
  ['ROUTE_NOT_FOUND', NOT_FOUND, '路由不存在'],
  ['ROUTE_TARGET_MODEL_DISABLED', 400, '主模型已停用'],
  ['CREDENTIAL_TEST_MODEL_MISMATCH', 400, '这个模型不属于该供应商'],
  ['MODEL_SPACE_DIMS_UNSUPPORTED', 400, '探测到的维度超出了这种向量类型支持的范围'],
];

describe('model hub error codes', () => {
  it.each(CODES)('%s has its own text', (code, status, text) => {
    expect(problemMessage(problem(code, status))).toBe(text);
  });

  it('has the English text as well', () => {
    for (const [code] of CODES) {
      expect(i18n.global.te(`errors.${code}`, 'en'), code).toBe(true);
    }
  });
});
