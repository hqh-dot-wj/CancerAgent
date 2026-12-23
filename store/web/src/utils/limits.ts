/** 输入的上限和格式，和接口契约（docs/api/store-openapi.json）一致，limits.test.ts 会比对 */
export const PASSWORD_MIN_LENGTH = 12;
export const PASSWORD_MAX_LENGTH = 128;
export const EMAIL_MAX_LENGTH = 254;
export const NAME_MAX_LENGTH = 64;
export const NAMESPACE_MAX_LENGTH = 100;
export const SEARCH_MAX_LENGTH = 100;
export const COMMENT_MAX_LENGTH = 2000;
export const REVOKE_NOTE_MAX_LENGTH = 500;
export const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
/** 发布者的标识会出现在地址里，建好以后不能改 */
export const PUBLISHER_NAME_PATTERN = /^[a-z0-9]+(-[a-z0-9]+)*$/;

/** 包文件的上限（store-v1.md 3.5）；超过的不用传上去再被拒 */
export const PACKAGE_MAX_BYTES = 8_388_608;
