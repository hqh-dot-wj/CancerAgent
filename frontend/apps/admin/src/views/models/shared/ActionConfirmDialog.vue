<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import { ElButton, ElDialog, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ReferenceOut, ReferencesOut } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { ConfirmRequest } from './confirmRequest';
import ReferenceList from './ReferenceList.vue';

defineOptions({ name: 'ActionConfirmDialog' });

/**
 * 停用、删除的确认框：先拉引用再显示说明与引用列表；删除时有引用就不给确认按钮。
 * 页面放一个，给 v-model 赋一个 ConfirmRequest 就打开，关闭时清回 undefined。
 * 确认后被拒（409 MODEL_HUB_RESOURCE_IN_USE，拉完引用后才被引用上的）时重新拉引用。
 */
const request = defineModel<ConfirmRequest | undefined>({ required: true });

const IN_USE = 'MODEL_HUB_RESOURCE_IN_USE';

const { t } = useI18n();
const load = useLatestLoad();
// 关闭动画期间内容不变
const shown = shallowRef<ConfirmRequest>();
const items = shallowRef<ReferenceOut[]>([]);
const running = ref(false);

const visible = computed({
  get: () => request.value !== undefined,
  set: (open: boolean) => {
    if (!open) {
      request.value = undefined;
    }
  },
});
const blocked = computed(() => shown.value?.blockWhenReferenced === true && items.value.length > 0);
const ready = computed(() => !load.loading && !load.failed);
const message = computed(() => (shown.value ? shown.value.message(items.value) : ''));

function noReferences(): Promise<ReferencesOut> {
  return Promise.resolve({ items: [] });
}

function loadReferences(): void {
  const task = shown.value?.references ?? noReferences;
  void load.run(task, (result) => {
    items.value = result.items;
  });
}

watch(
  request,
  (next) => {
    if (next) {
      shown.value = next;
      items.value = [];
      loadReferences();
    }
  },
  { immediate: true },
);

async function confirm(): Promise<void> {
  const target = shown.value;
  if (!target || running.value || !ready.value) {
    return;
  }
  running.value = true;
  try {
    await target.run();
    request.value = undefined;
  } catch (error) {
    if (problemCode(error) === IN_USE && target.references) {
      loadReferences();
    } else {
      showProblem(error);
    }
  } finally {
    running.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    class="action-confirm"
    :title="shown?.title"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
  >
    <div v-loading="load.loading" class="action-confirm__body">
      <EmptyState v-if="load.failed" :text="t('common.loadFailed')">
        <ElButton link type="primary" @click="loadReferences">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <template v-else-if="!load.loading">
        <p class="action-confirm__message">{{ message }}</p>
        <ReferenceList v-if="items.length > 0" class="action-confirm__references" :items="items" />
      </template>
    </div>
    <template #footer>
      <ElButton @click="visible = false">
        {{ blocked ? t('common.close') : t('common.cancel') }}
      </ElButton>
      <ElButton
        v-if="!blocked"
        class="action-confirm__ok"
        :type="shown?.danger ? 'danger' : 'primary'"
        :disabled="!ready"
        :loading="running"
        @click="confirm"
      >
        {{ shown?.confirmText }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.action-confirm {
  &__body {
    min-height: 48px;
  }

  &__message {
    margin: 0;
    line-height: 1.6;
    color: var(--ap-text-primary);
  }

  &__references {
    margin-top: 12px;
  }
}
</style>
