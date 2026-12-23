import { apiPath, request } from './http';
import type {
  Account,
  AccountKind,
  AccountLink,
  ActiveStatus,
  CursorPage,
  InvitationInfo,
  LoginInput,
  Me,
  TotpSecret,
} from './types';

/** 登录、两步验证、一次性链接和账号管理（docs/design/store-v1.md 4.2） */

export function login(input: LoginInput): Promise<Me> {
  return request('/auth/login', { method: 'POST', body: input });
}

export function logout(): Promise<void> {
  return request('/auth/logout', { method: 'POST' });
}

export function getMe(): Promise<Me> {
  return request('/me');
}

/** 绑定或换绑两步验证的第一步：再验一次密码（换绑还要现在的验证码），拿到新的密钥 */
export function startTotp(password: string, totpCode?: string): Promise<TotpSecret> {
  return request('/auth/totp', {
    method: 'POST',
    body: { password, totp_code: totpCode },
  });
}

export function confirmTotp(totpCode: string): Promise<void> {
  return request('/auth/totp/confirm', { method: 'POST', body: { totp_code: totpCode } });
}

export function getAccountLink(token: string): Promise<AccountLink> {
  return request(apiPath`/account-links/${token}`);
}

export function startLinkTotp(token: string): Promise<TotpSecret> {
  return request(apiPath`/account-links/${token}/totp`, { method: 'POST' });
}

export function acceptAccountLink(
  token: string,
  input: { password: string; totp_code?: string },
): Promise<void> {
  return request(apiPath`/account-links/${token}/accept`, { method: 'POST', body: input });
}

export function getInvitation(token: string): Promise<InvitationInfo> {
  return request(apiPath`/invitations/${token}`);
}

export function acceptInvitation(
  token: string,
  input: { display_name: string; password: string },
): Promise<void> {
  return request(apiPath`/invitations/${token}/accept`, { method: 'POST', body: input });
}

export interface AccountQuery {
  q?: string;
  kind?: AccountKind;
  status?: ActiveStatus;
  cursor?: string;
}

export function listAccounts(query: AccountQuery): Promise<CursorPage<Account>> {
  return request('/admin/accounts', { query: { ...query } });
}

export function disableAccount(accountId: string): Promise<Account> {
  return request(apiPath`/admin/accounts/${accountId}/disable`, { method: 'POST' });
}

export function enableAccount(accountId: string): Promise<Account> {
  return request(apiPath`/admin/accounts/${accountId}/enable`, { method: 'POST' });
}
