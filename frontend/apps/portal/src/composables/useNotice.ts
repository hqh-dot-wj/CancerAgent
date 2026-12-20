import { readonly, ref } from 'vue';

/** 一条提示显示多久 */
const NOTICE_DURATION_MS = 3_000;

const message = ref('');
let timer: ReturnType<typeof setTimeout> | undefined;

/** 当前的短暂提示（如「密码已修改」），由 PortalLayout 在页面角落显示并播报 */
export const notice = readonly(message);

/** 显示一条短暂提示，几秒后自动消失；新的提示覆盖旧的 */
export function showNotice(text: string): void {
  message.value = text;
  clearTimeout(timer);
  timer = setTimeout(() => {
    message.value = '';
  }, NOTICE_DURATION_MS);
}
