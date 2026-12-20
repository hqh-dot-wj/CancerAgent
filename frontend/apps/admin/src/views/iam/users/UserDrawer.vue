<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { ElDrawer, ElTabPane, ElTabs } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { GroupOut } from '@/api/groups';
import type { RoleOut } from '@/api/roles';
import type { UserOut } from '@/api/users';
import UserDrawerActions from './UserDrawerActions.vue';
import UserGroupsTab from './UserGroupsTab.vue';
import UserProfileTab from './UserProfileTab.vue';
import UserRolesTab from './UserRolesTab.vue';
import UserSessionsTab from './UserSessionsTab.vue';
import UserStatusTags from './UserStatusTags.vue';
import { useActor } from './useReferenceData';
import { userActionRules } from './userRules';

type Tab = 'profile' | 'groups' | 'roles' | 'sessions';

/**
 * 用户详情：标题是姓名，头部放状态和操作；页签为资料、部门、角色、会话。
 * 每次改动成功都把新的 UserOut 交给父组件（更新抽屉并刷新列表）。
 */
const props = defineProps<{
  user: UserOut;
  groups: GroupOut[];
  roles: RoleOut[];
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  changed: [user: UserOut];
  deleted: [];
}>();

const { t } = useI18n();
const { has } = useCan();
const actor = useActor();
const tab = ref<Tab>('profile');

const rules = computed(() => userActionRules(props.user, actor.value));
const isSelf = computed(() => props.user.id === actor.value.userId);
const showSessions = computed(() => rules.value.sessions && has('iam.session.read'));

// 每次打开都从资料页签开始（destroy-on-close 让各页签的编辑状态、会话列表重新来过）
watch(visible, (open) => {
  if (open) {
    tab.value = 'profile';
  }
});

// 权限刷新后会话页签可能消失，不能停在空白页签上
watch(showSessions, (shown) => {
  if (!shown && tab.value === 'sessions') {
    tab.value = 'profile';
  }
});
</script>

<template>
  <ElDrawer
    v-model="visible"
    size="720px"
    append-to-body
    destroy-on-close
    header-class="user-drawer__header"
  >
    <!-- 抽屉的 aria-labelledby 指向 titleId：姓名就是抽屉的可访问名称 -->
    <template #header="{ titleId }">
      <div class="user-drawer__head">
        <div class="user-drawer__title">
          <h2 :id="titleId" class="user-drawer__name">{{ user.display_name }}</h2>
          <UserStatusTags :user="user" />
        </div>
        <UserDrawerActions
          :user="user"
          :rules="rules"
          :is-self="isSelf"
          @changed="emit('changed', $event)"
          @deleted="emit('deleted')"
        />
      </div>
    </template>
    <ElTabs :key="user.id" v-model="tab">
      <ElTabPane :label="t('users.tabs.profile')" name="profile">
        <UserProfileTab :user="user" />
      </ElTabPane>
      <ElTabPane :label="t('users.fields.groups')" name="groups">
        <UserGroupsTab
          :user="user"
          :groups="groups"
          :editable="rules.editGroups"
          @changed="emit('changed', $event)"
        />
      </ElTabPane>
      <ElTabPane :label="t('users.fields.roles')" name="roles">
        <UserRolesTab
          :user="user"
          :roles="roles"
          :actor="actor"
          :editable="rules.editRoles"
          @changed="emit('changed', $event)"
        />
      </ElTabPane>
      <ElTabPane v-if="showSessions" :label="t('users.tabs.sessions')" name="sessions" lazy>
        <UserSessionsTab :user="user" :is-self="isSelf" />
      </ElTabPane>
    </ElTabs>
  </ElDrawer>
</template>

<style scoped lang="scss">
// 头部有两行（姓名、操作），关闭按钮对齐第一行
:global(.user-drawer__header) {
  align-items: flex-start;
  margin-bottom: 12px;
}

.user-drawer {
  &__head {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 12px;
    min-width: 0;
  }

  &__title {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }

  &__name {
    margin: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
    white-space: nowrap;
  }
}
</style>
