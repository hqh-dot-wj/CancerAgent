/**
 * 文件下载（如审计日志导出的 CSV）：request() 一律按 JSON 解析响应，下载走这里拿 Blob。
 * 与 request() 一致：带 Cookie 与 X-Requested-With: fetch；失败时解析 problem+json，
 * 401 / 403 先交给 onUnauthorized / onForbidden，再抛 ProblemDetailError。
 */

import type { ApiClientConfig } from './http';
import { problemError } from './problem';
import { buildQuery, type QueryParams } from './query';

// 与 http.ts 的 REQUESTED_WITH 相同（后端 CSRF 校验要求该头非空）；那边暂不能改动，先各写一份
const REQUESTED_WITH = 'fetch';
const DEFAULT_ACCEPT = '*/*';
/** 留给浏览器开始下载的时间：点击后立刻回收 URL，部分浏览器会取消下载 */
export const OBJECT_URL_REVOKE_DELAY_MS = 10_000;

export interface DownloadOptions {
  /** 查询参数，undefined / null / 空串会被跳过 */
  query?: QueryParams;
  /** Accept 头，默认 *\/*（出错时后端照样返回 problem+json） */
  accept?: string;
  signal?: AbortSignal;
}

export interface DownloadedFile {
  blob: Blob;
  /** Content-Disposition 里的文件名；响应没给时为 undefined */
  filename: string | undefined;
}

const EXTENDED_FILENAME = /(?:^|;)\s*filename\*\s*=\s*([^']*)'[^']*'([^;]+)/i;
const PLAIN_FILENAME = /(?:^|;)\s*filename\s*=\s*("(?:\\.|[^"\\])*"|[^;]*)/i;
const PATH_SEPARATORS = /[\\/]/g;

function decodeExtended(charset: string, value: string): string | undefined {
  if (charset.trim().toLowerCase() !== 'utf-8') {
    return undefined;
  }
  try {
    return decodeURIComponent(value.trim());
  } catch {
    return undefined;
  }
}

function unquote(value: string): string {
  const trimmed = value.trim();
  if (!trimmed.startsWith('"')) {
    return trimmed;
  }
  return trimmed.slice(1, -1).replace(/\\(.)/g, '$1');
}

/**
 * 从 Content-Disposition 取文件名（RFC 6266）：优先 filename*=UTF-8''…，其次 filename="…"。
 * 去掉路径分隔符，避免文件名里带目录。取不到时返回 undefined。
 */
export function filenameFromDisposition(header: string | null | undefined): string | undefined {
  if (!header) {
    return undefined;
  }
  const extended = EXTENDED_FILENAME.exec(header);
  const plain = PLAIN_FILENAME.exec(header);
  const name =
    (extended ? decodeExtended(extended[1] ?? '', extended[2] ?? '') : undefined) ??
    (plain ? unquote(plain[1] ?? '') : undefined);
  const safe = name?.replace(PATH_SEPARATORS, '_');
  return safe || undefined;
}

/** 下载客户端：配置与 createApiClient 相同，两者可以共用一个 config 对象 */
export function createDownloader(config: ApiClientConfig = {}) {
  const baseUrl = (config.baseUrl ?? '').replace(/\/$/, '');
  const fetchFn = config.fetchImpl ?? globalThis.fetch.bind(globalThis);

  /** GET 一个文件，返回 Blob 与响应给出的文件名 */
  async function download(path: string, options: DownloadOptions = {}): Promise<DownloadedFile> {
    const query = options.query ? buildQuery(options.query) : '';
    const response = await fetchFn(`${baseUrl}${path}${query}`, {
      method: 'GET',
      headers: { Accept: options.accept ?? DEFAULT_ACCEPT, 'X-Requested-With': REQUESTED_WITH },
      credentials: 'include',
      signal: options.signal,
    });
    if (!response.ok) {
      throw await problemError(response, config);
    }
    const blob = await response.blob();
    return { blob, filename: filenameFromDisposition(response.headers.get('content-disposition')) };
  }

  return { download };
}

export type Downloader = ReturnType<typeof createDownloader>;

/** 让浏览器把 Blob 存成文件：临时的 a[download] 点一下就移除，稍后回收对象 URL */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.rel = 'noopener';
  link.style.display = 'none';
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), OBJECT_URL_REVOKE_DELAY_MS);
  }
}
