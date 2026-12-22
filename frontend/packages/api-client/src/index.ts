/**
 * 由后端 OpenAPI 通过 openapi-typescript 生成的类型与统一 RFC 9457 HTTP 客户端出口。
 */

export type { components, operations, paths } from './generated/schema';
export {
  createDownloader,
  filenameFromDisposition,
  OBJECT_URL_REVOKE_DELAY_MS,
  saveBlob,
  type DownloadedFile,
  type Downloader,
  type DownloadOptions,
} from './download';
export {
  createApiClient,
  ProblemDetailError,
  type ApiClient,
  type ApiClientConfig,
  type ApiRequestOptions,
  type ProblemDetail,
} from './http';
export {
  createMetaClient,
  problemExtensions,
  ProblemExtensionsError,
  problemIssues,
  type MetaClient,
  type MetaResponse,
  type ProblemExtensions,
} from './meta';
export {
  describeProblem,
  notifyProblem,
  problemCode,
  problemError,
  readProblem,
  type ProblemTranslator,
} from './problem';
export { buildQuery, type QueryParams, type QueryValue } from './query';
