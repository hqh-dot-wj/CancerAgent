<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import PageHeader from '@/components/common/PageHeader.vue';
import NamespacePanel from '@/components/publisher/NamespacePanel.vue';
import { useSessionStore } from '@/stores/session';

/** 发布者自己的命名空间：申领、照着加 TXT 记录、验证 */
defineOptions({ name: 'NamespacesView' });

const { t } = useI18n();
const session = useSessionStore();
const publisher = computed(() => session.me?.publisher);
const adding = ref(false);
</script>

<template>
  <div v-if="publisher">
    <PageHeader :title="t('menus.namespaces')">
      <template v-if="session.canPublish" #actions>
        <ElButton type="primary" @click="adding = true">{{ t('namespaces.claim') }}</ElButton>
      </template>
    </PageHeader>
    <NamespacePanel
      v-model:adding="adding"
      :publisher="publisher.name"
      :as-admin="false"
      :disabled="!session.canPublish"
    />
  </div>
</template>
