import { describe, expect, it } from 'vitest';
import { safeRedirect } from './redirect';

describe('safeRedirect', () => {
  it('站内的路径原样返回，带上查询参数', () => {
    expect(safeRedirect('/packages/com.example/tool?tab=files')).toBe(
      '/packages/com.example/tool?tab=files',
    );
  });

  it.each([
    ['完整的网址', 'https://other.example.test/login'],
    ['省略协议的网址', '//other.example.test'],
    ['反斜杠，浏览器会当成斜杠', '/\\other.example.test'],
    ['制表符，浏览器会丢掉它，变成 //', '/\t/other.example.test'],
    ['换行', '/\n/other.example.test'],
    ['没有开头的斜杠', 'packages'],
    ['空串', ''],
    ['查询参数重复了，是数组', ['/packages', '/upload']],
    ['没有', undefined],
  ])('%s：回首页', (_, target) => {
    expect(safeRedirect(target)).toBe('/');
  });
});
