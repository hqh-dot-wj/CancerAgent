/**
 * 开发环境依赖预构建列表（对齐 pure-admin-thin build/optimize.ts）。
 * 提前预构建高频公共依赖，减少开发环境切换页面时的二次依赖发现与整页重载。
 */
export const optimizeInclude: string[] = ['vue', 'vue-router', 'pinia', 'vue-i18n', 'dompurify'];

export const optimizeExclude: string[] = ['@iconify/json'];
