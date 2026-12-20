<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, vLoading } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { listPermissions, listRoles, type PermissionOut, type RoleOut } from '@/api/roles';
import EmptyState from '@/components/common/EmptyState.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import RoleDetail from './roles/RoleDetail.vue';
import RoleFormDialog from './roles/RoleFormDialog.vue';
import RoleList from './roles/RoleList.vue';
import { pickSelectedRole } from './roles/roleRules';

/**
 * 角色页：左侧角色列表，右侧选中角色的详情（权限、成员）。
 * 新建角色只填名称和描述，建好后选中它，在「权限」页签里勾选权限。
 */
defineOptions({ name: 'IamRolesView' });

const { t } = useI18n();
const { has } = useCan();
const roles = shallowRef<RoleOut[]>([]);
const catalog = shallowRef<PermissionOut[]>([]);
// 连续刷新时只认最后一次；首次加载失败由空态显示「加载失败」，已有数据时提示，列表保持原样
const load = useLatestLoad({
  onError: (error) => {
    if (roles.value.length > 0) {
      showProblem(error);
    }
  },
});
const selectedId = ref('');
const form = reactive<{ visible: boolean; role?: RoleOut }>({ visible: false, role: undefined });

const selected = computed(() => roles.value.find((role) => role.id === selectedId.value));
const canManage = computed(() => has('iam.role.manage'));
const firstLoad = computed(() => load.loading && roles.value.length === 0);

/** 角色列表每次都重新取（人数会变）；权限目录只取一次 */
function reload(): Promise<void> {
  const cached = catalog.value.length > 0 ? catalog.value : undefined;
  return load.run(
    (signal) => Promise.all([listRoles(signal), cached ?? listPermissions(signal)]),
    ([nextRoles, nextCatalog]) => {
      roles.value = nextRoles;
      catalog.value = nextCatalog;
      selectedId.value = pickSelectedRole(nextRoles, selectedId.value);
    },
  );
}

function openCreate(): void {
  form.role = undefined;
  form.visible = true;
}

function openEdit(): void {
  form.role = selected.value;
  form.visible = true;
}

async function onSaved(role: RoleOut): Promise<void> {
  selectedId.value = role.id;
  await reload();
}

/** 保存权限时接口已返回新的角色，直接换上；分配情况变了才重新取列表 */
function onChanged(role?: RoleOut): void {
  if (role) {
    roles.value = roles.value.map((item) => (item.id === role.id ? role : item));
    return;
  }
  void reload();
}

void reload();
</script>

<template>
  <div class="roles-view">
    <PageHeader :title="t('menus.roles')">
      <template #actions>
        <Can perm="iam.role.manage">
          <ElButton type="primary" :icon="Plus" @click="openCreate">
            {{ t('roles.create') }}
          </ElButton>
        </Can>
      </template>
    </PageHeader>
    <div v-if="firstLoad" v-loading="true" class="roles-view__placeholder" />
    <EmptyState v-else-if="load.failed && roles.length === 0" :text="t('common.loadFailed')">
      <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
    </EmptyState>
    <EmptyState v-else-if="roles.length === 0" :text="t('roles.empty')">
      <template v-if="canManage" #default>
        <ElButton type="primary" :icon="Plus" @click="openCreate">
          {{ t('roles.create') }}
        </ElButton>
      </template>
    </EmptyState>
    <div v-else class="roles-view__body">
      <aside class="roles-view__panel roles-view__list">
        <RoleList v-model="selectedId" :roles="roles" />
      </aside>
      <section class="roles-view__panel">
        <RoleDetail
          v-if="selected"
          :role="selected"
          :catalog="catalog"
          @edit="openEdit"
          @deleted="reload"
          @changed="onChanged"
        />
      </section>
    </div>
    <RoleFormDialog v-if="canManage" v-model="form.visible" :role="form.role" @saved="onSaved" />
  </div>
</template>

<style scoped lang="scss">
.roles-view {
  &__placeholder {
    min-height: 240px;
  }

  &__body {
    display: grid;
    grid-template-columns: 260px minmax(0, 1fr);
    gap: 16px;
    align-items: start;
  }

  &__panel {
    min-width: 0;
    padding: 16px;
    background: var(--ap-bg-surface);
    border: 1px solid var(--ap-border-color);
    border-radius: 8px;
  }

  &__list {
    position: sticky;
    top: 0;
    max-height: calc(100vh - 160px);
    padding: 8px;
    overflow-y: auto;
  }
}
</style>
