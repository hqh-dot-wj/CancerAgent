import { describe, expect, it } from 'vitest';
import { sanitizeRenderedHtml } from './sanitize';

describe('sanitizeRenderedHtml', () => {
  it('strips script tags and inline event handlers from untrusted model output', () => {
    const dirty = '<p>正常内容</p><img src="x" onerror="alert(1)"><script>alert(2)</script>';
    const clean = sanitizeRenderedHtml(dirty);
    expect(clean).toContain('<p>正常内容</p>');
    expect(clean).not.toContain('<script');
    expect(clean).not.toContain('onerror');
  });
});
