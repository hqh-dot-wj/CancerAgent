<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { listMigrations, type MigrationOut, type MigrationStatus } from '@/api/knowledgeSpaces';
import { useModelCatalog } from '@/components/model';
import { useCursorList } from '@/composables/useCursorList';
import { useInterval } from '@/composables/useInterval';
import { kbAllows, type KnowledgeTabProps, useTabActive } from '../tabs';
import ForceSwitchDialog from './ForceSwitchDialog.vue';
import MigrationDrawer from './MigrationDrawer.vue';
import MigrationStartDialog from './MigrationStartDialog.vue';
import MigrationTable from './MigrationTable.vue';
import { hasOpen, hasRunning, retentionOf, statusChanged, statusIndex } from './migrationRules';

/**
 * 换模型页签（docs/design/admin-knowledge-v1.md 第 4.8 节）：顶部是当前空间与保留期空间，
 * 下面是迁移表格，点行打开详情。有后台推进中的迁移且页签正显示时每 5 秒刷新本页；
 * 迁移状态一变就 emit changed，因为知识库的空间字段会跟着变。
 */
defineOptions({ name: 'KnowledgeSpacesTab' });

const props = defineProps<KnowledgeTabProps>();

const emit = defineEmits<{
  changed: [];
}>();

const POLL_MS = 5000;

const { t } = useI18n();
const catalog = useModelCatalog();
const tabActive = useTabActive('spaces');
const list = useCursorList((cursor) => listMigrations(props.kb.id, cursor));

const starting = ref(false);
const forcing = ref(false);
const forceId = ref<string>();
const forceSnapshot = shallowRef<MigrationOut>();
const detailOpen = ref(false);
const detailSnapshot = shallowRef<MigrationOut>();

const editable = computed(() => kbAllows(props.kb, 'edit'));
// 选目标空间要读模型目录：没有 model.read 时下拉是空的，按钮不出现
const canStart = computed(() => editable.value && catalog.available);
// 知识库上还挂着迁移目标或保留期空间时后端不让发起；本页的行比知识库刷新得早，两边都看
const blocked = computed(
  () =>
    props.kb.pending_space_id !== null ||
    props.kb.previous_space_id !== null ||
    hasOpen(list.items),
);
const retention = computed(() => retentionOf(list.items, props.kb.previous_space_id));
// 强制切换框里的指标取本页最新的那一行（409 之后重新加载过）
const forceTarget = computed(
  () => list.items.find((item) => item.id === forceId.value) ?? forceSnapshot.value,
);

// 详情里的进度跟着本页轮询更新
const detailTarget = computed(
  () => list.items.find((item) => item.id === detailSnapshot.value?.id) ?? detailSnapshot.value,
);

useInterval(() => list.refresh(), POLL_MS, {
  active: () => tabActive.value && hasRunning(list.items),
});

let seen: ReadonlyMap<string, MigrationStatus> = new Map();
watch(
  () => list.items,
  (items) => {
    const changed = statusChanged(seen, items);
    seen = statusIndex(items);
    if (changed) {
      emit('changed');
    }
  },
);

watch(
  () => props.kb.id,
  () => void list.reset(),
);

function onStarted(): void {
  void list.reset();
  emit('changed');
}

function openDetail(migration: MigrationOut): void {
  detailSnapshot.value = migration;
  detailOpen.value = true;
}

function openForce(migration: MigrationOut): void {
  forceId.value = migration.id;
  forceSnapshot.value = migration;
  forcing.value = true;
}
</script>

<template>
  <div class="spaces-tab">
    <div class="spaces-tab__bar">
      <dl class="spaces-tab__readouts">
        <div class="spaces-tab__readout">
          <dt>{{ t('kbSpaces.currentSpace') }}</dt>
          <dd>{{ catalog.spaceLabel(kb.space_id) }}</dd>
        </div>
        <div v-if="kb.previous_space_id !== null" class="spaces-tab__readout">
          <dt>{{ t('kbSpaces.previousSpace') }}</dt>
          <dd>
            {{ catalog.spaceLabel(kb.previous_space_id) }}
            <template v-if="retention?.retire_after">
              · {{ t('kbSpaces.retainUntil', { time: formatDateTime(retention.retire_after) }) }}
            </template>
          </dd>
        </div>
      </dl>
      <ElButton v-if="canStart" type="primary" :disabled="blocked" @click="starting = true">
        {{ t('kbSpaces.start') }}
      </ElButton>
    </div>
    <MigrationTable
      :list="list"
      :kb-id="kb.id"
      :editable="editable"
      @force="openForce"
      @acted="list.reload()"
      @open="openDetail"
    />
    <MigrationDrawer
      v-if="detailTarget"
      v-model="detailOpen"
      :kb-id="kb.id"
      :migration="detailTarget"
    />
    <MigrationStartDialog v-if="canStart" v-model="starting" :kb="kb" @started="onStarted" />
    <ForceSwitchDialog
      v-if="editable"
      v-model="forcing"
      :kb-id="kb.id"
      :migration="forceTarget"
      @acted="list.reload()"
    />
  </div>
</template>

<style scoped lang="scss">
.spaces-tab {
  display: flex;
  flex-direction: column;
  gap: 16px;

  &__bar {
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    align-items: center;
    justify-content: space-between;
  }

  &__readouts {
    display: flex;
    flex-wrap: wrap;
    gap: 32px;
    margin: 0;
  }

  &__readout {
    display: flex;
    gap: 8px;
    align-items: baseline;

    dt {
      font-size: 13px;
      color: var(--ap-text-secondary);
    }

    dd {
      margin: 0;
      color: var(--ap-text-primary);
    }
  }
}
</style>
