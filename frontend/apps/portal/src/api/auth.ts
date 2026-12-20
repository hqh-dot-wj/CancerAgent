import { createSessionApi } from '@agent-platform/auth';
import { api } from './client';

/** 登录、退出、/me、改密（与管理后台共用 /api/auth/v1） */
export const authApi = createSessionApi(api);
