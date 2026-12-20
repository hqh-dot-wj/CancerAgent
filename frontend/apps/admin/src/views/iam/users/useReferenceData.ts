import { useCan } from '@agent-platform/auth';
import { computed, type ComputedRef, onMounted, shallowRef, type ShallowRef } from 'vue';
import { type GroupOut, listGroups } from '@/api/groups';
import { listRoles, type RoleOut } from '@/api/roles';
import { useSessionStore } from '@/stores/session';
import type { Actor } from './userRules';

export interface ReferenceData {
  /** 全部部门（建树、显示完整路径） */
  groups: ShallowRef<GroupOut[]>;
  /** 全部角色（筛选、分配角色） */
  roles: ShallowRef<RoleOut[]>;
}

/**
 * 用户页共用的部门与角色：筛选、新建、详情都用这一份，进页面时各拉一次。
 * 没有 iam.group.read / iam.role.read 时不拉，用到它们的筛选和编辑入口也不出现；
 * 拉取失败时保持空列表，下拉里显示「暂无部门」等空态。
 */
export function useReferenceData(): ReferenceData {
  const { has } = useCan();
  const groups = shallowRef<GroupOut[]>([]);
  const roles = shallowRef<RoleOut[]>([]);

  onMounted(() => {
    if (has('iam.group.read')) {
      listGroups().then(
        (items) => (groups.value = items),
        () => undefined,
      );
    }
    if (has('iam.role.read')) {
      listRoles().then(
        (items) => (roles.value = items),
        () => undefined,
      );
    }
  });

  return { groups, roles };
}

/** 当前登录人，供 userActionRules、canAssignRole 判断 */
export function useActor(): ComputedRef<Actor> {
  const session = useSessionStore();
  return computed(() => ({
    userId: session.me?.user.id,
    isSuperAdmin: session.isSuperAdmin,
    permissions: session.permissions,
  }));
}
