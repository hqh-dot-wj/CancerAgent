import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  createDownloader,
  filenameFromDisposition,
  OBJECT_URL_REVOKE_DELAY_MS,
  saveBlob,
} from './download';
import { ProblemDetailError } from './http';

function csvResponse(body: string, disposition?: string): Response {
  const headers: Record<string, string> = { 'content-type': 'text/csv; charset=utf-8' };
  if (disposition) {
    headers['content-disposition'] = disposition;
  }
  return new Response(body, { status: 200, headers });
}

function problemResponse(status: number, code: string): Response {
  return new Response(JSON.stringify({ type: 'about:blank', title: code, status, code }), {
    status,
    headers: { 'content-type': 'application/problem+json' },
  });
}

describe('createDownloader', () => {
  it('sends the CSRF header and cookies, and returns the blob with its file name', async () => {
    const body = '\ufeffid\n1\n';
    const fetchImpl = vi.fn<typeof fetch>(async () =>
      csvResponse(body, 'attachment; filename="audit-20261220-101010.csv"'),
    );
    const { download } = createDownloader({ baseUrl: '/api/', fetchImpl });

    const file = await download('/admin/v1/audit/logs/export', {
      query: { actor: '张三', outcome: undefined, category: '' },
    });

    const [url, init] = fetchImpl.mock.calls[0] ?? [];
    expect(String(url)).toBe('/api/admin/v1/audit/logs/export?actor=%E5%BC%A0%E4%B8%89');
    expect(init?.method).toBe('GET');
    expect(init?.credentials).toBe('include');
    expect(init?.headers).toMatchObject({ 'X-Requested-With': 'fetch', Accept: '*/*' });
    expect(file.filename).toBe('audit-20261220-101010.csv');
    // jsdom 的 Blob 没有 text()：按字节数核对内容原样带回
    expect(file.blob.size).toBe(new TextEncoder().encode(body).length);
    expect(file.blob.type).toContain('text/csv');
  });

  it('leaves the file name undefined when the response has none', async () => {
    const { download } = createDownloader({ fetchImpl: async () => csvResponse('a') });
    await expect(download('/x')).resolves.toMatchObject({ filename: undefined });
  });

  it('throws ProblemDetailError and calls the status hooks', async () => {
    const onUnauthorized = vi.fn();
    const onForbidden = vi.fn();
    const responses = [problemResponse(401, 'UNAUTHENTICATED'), problemResponse(403, 'DENIED')];
    const { download } = createDownloader({
      fetchImpl: async () => responses.shift() ?? problemResponse(500, 'X'),
      onUnauthorized,
      onForbidden,
    });

    await expect(download('/x')).rejects.toMatchObject({ problem: { code: 'UNAUTHENTICATED' } });
    await expect(download('/x')).rejects.toBeInstanceOf(ProblemDetailError);
    expect(onUnauthorized).toHaveBeenCalledWith(expect.objectContaining({ status: 401 }));
    expect(onForbidden).toHaveBeenCalledWith(expect.objectContaining({ code: 'DENIED' }));
  });

  it('falls back to the status text when the error body is not JSON', async () => {
    const { download } = createDownloader({
      fetchImpl: async () =>
        new Response('gateway down', { status: 502, statusText: 'Bad Gateway' }),
    });
    await expect(download('/x')).rejects.toMatchObject({
      problem: { type: 'about:blank', title: 'Bad Gateway', status: 502 },
    });
  });
});

describe('filenameFromDisposition', () => {
  it.each([
    ['attachment; filename="audit.csv"', 'audit.csv'],
    ['attachment; filename=plain.csv', 'plain.csv'],
    ['attachment; filename="say \\"hi\\".csv"', 'say "hi".csv'],
    ["attachment; filename*=UTF-8''%E5%AE%A1%E8%AE%A1.csv", '审计.csv'],
    ['attachment; filename="fallback.csv"; filename*=utf-8\'\'%E6%97%A5%E5%BF%97.csv', '日志.csv'],
    ['attachment; filename*=UTF-8\'\'%E0%A4%A; filename="broken.csv"', 'broken.csv'],
    ['attachment; filename*=ISO-8859-1\'\'x.csv; filename="latin.csv"', 'latin.csv'],
    ['attachment; filename="../../etc/passwd"', '.._.._etc_passwd'],
  ])('%s → %s', (header, expected) => {
    expect(filenameFromDisposition(header)).toBe(expected);
  });

  it('returns undefined without a usable name', () => {
    expect(filenameFromDisposition(null)).toBeUndefined();
    expect(filenameFromDisposition('attachment')).toBeUndefined();
    expect(filenameFromDisposition('attachment; filename=""')).toBeUndefined();
  });
});

describe('saveBlob', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('clicks a temporary download link and revokes the URL later', () => {
    vi.useFakeTimers();
    const createObjectURL = vi.fn(() => 'blob:mock');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL, revokeObjectURL }));
    const clicked: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicked.push(this);
    });

    saveBlob(new Blob(['x']), 'audit.csv');

    expect(clicked).toHaveLength(1);
    expect(clicked[0]?.download).toBe('audit.csv');
    expect(clicked[0]?.getAttribute('href')).toBe('blob:mock');
    expect(document.querySelector('a[download]')).toBeNull();
    expect(revokeObjectURL).not.toHaveBeenCalled();

    vi.advanceTimersByTime(OBJECT_URL_REVOKE_DELAY_MS);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock');
    vi.unstubAllGlobals();
  });
});
