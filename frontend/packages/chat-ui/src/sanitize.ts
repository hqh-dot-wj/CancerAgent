import DOMPurify from 'dompurify';

/**
 * 清洗经 Markdown 渲染后的不可信模型输出 HTML（对齐 docs/architecture.md 第 7.3 & 12.1 节）。
 * 遵循原则 2「出错就拒绝」：当前运行环境不支持 DOMPurify 时显式抛错，绝不静默透传原文。
 */
export function sanitizeRenderedHtml(dirtyHtml: string): string {
  if (!DOMPurify.isSupported) {
    throw new Error('DOMPurify is not supported in the current runtime environment');
  }
  return DOMPurify.sanitize(dirtyHtml, {
    USE_PROFILES: { html: true },
  });
}
