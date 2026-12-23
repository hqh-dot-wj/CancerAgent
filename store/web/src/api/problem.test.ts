import { afterEach, describe, expect, it } from 'vitest';
import { setI18nLocale } from '@/plugins/i18n';
import { StoreApiError } from './http';
import { isNotFound, problemCode, problemMessage } from './problem';

function makeError(
  status: number,
  code: string | undefined,
  extra: { title?: string; detail?: string; requestId?: string } = {},
): StoreApiError {
  return new StoreApiError(status, { title: '后端的标题', issues: [], ...extra, code });
}

afterEach(() => setI18nLocale('zh-CN'));

describe('problemMessage', () => {
  it('有文案的错误码用文案', () => {
    expect(problemMessage(makeError(409, 'VERSION_EXISTS'))).toBe('这个版本号已经上传过了');
  });

  it('输入不合要求（VALIDATION_ERROR）两种语言都有文案，不显示后端给开发看的标题', () => {
    const detail = '/body/email：String should match pattern';
    const error = makeError(422, 'VALIDATION_ERROR', { detail });
    expect(problemMessage(error)).toBe('提交的内容不符合要求');
    setI18nLocale('en');
    expect(problemMessage(error)).toBe('The submitted data is not valid');
  });

  it('没有文案的显示后端给的标题；原型上的名字不当成有文案', () => {
    const detail = '/body/file：Field required';
    expect(problemMessage(makeError(422, 'SOMETHING_NEW', { detail }))).toBe('后端的标题');
    expect(problemMessage(makeError(409, 'constructor'))).toBe('后端的标题');
    expect(problemMessage(makeError(409, 'SOMETHING_NEW', { title: '', detail }))).toBe(detail);
  });

  it('不是后端给的错误（网关的 502）不显示它的标题', () => {
    expect(problemMessage(makeError(502, undefined, { title: 'Bad Gateway' }))).toBe(
      '请求失败，请稍后再试',
    );
  });

  it('服务器出错时附上请求编号，别的错误不附', () => {
    const extra = { requestId: 'req-1' };
    expect(problemMessage(makeError(500, 'STORE_INTERNAL_ERROR', extra))).toBe(
      '服务器出错了（请求编号 req-1）',
    );
    expect(problemMessage(makeError(404, 'PACKAGE_NOT_FOUND', extra))).toBe('包不存在');
  });

  it('请求没发出去说是网络问题，别的意外只说失败', () => {
    expect(problemMessage(new TypeError('Failed to fetch'))).toBe('连不上服务器，请检查网络');
    expect(problemMessage(new Error('x'))).toBe('请求失败，请稍后再试');
  });
});

describe('isNotFound', () => {
  it('后端说不存在才算；接口路径不存在、网关的 404 不算', () => {
    expect(isNotFound(makeError(404, 'PACKAGE_NOT_FOUND'))).toBe(true);
    expect(isNotFound(makeError(404, 'HTTP_404'))).toBe(false);
    expect(isNotFound(makeError(404, undefined))).toBe(false);
    expect(isNotFound(makeError(403, 'PERMISSION_DENIED'))).toBe(false);
    expect(isNotFound(new Error('x'))).toBe(false);
  });
});

it('problemCode 只认接口错误', () => {
  expect(problemCode(makeError(409, 'VERSION_BUSY'))).toBe('VERSION_BUSY');
  expect(problemCode(new Error('x'))).toBeUndefined();
});
