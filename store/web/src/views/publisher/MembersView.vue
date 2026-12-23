<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import PageHeader from '@/components/common/PageHeader.vue';
import MemberPanel from '@/components/publisher/MemberPanel.vue';
import { useSessionStore } from '@/stores/session';

/** 发布者自己的成员，负责人用 */
defineOptions({ name: 'MembersView' });

const { t } = useI18n();
const session = useSessionStore();
const publisher = computed(() => session.me?.publisher);
const inviting = ref(false);
</script>

<template>
  <div v-if="publisher">
    <PageHeader :title="t('menus.members')">
      <template v-if="session.canPublish" #actions>
        <ElButton type="primary" @click="inviting = true">{{ t('members.invite') }}</ElButton>
      </template>
    </PageHeader>
    <MemberPanel
      v-model:inviting="inviting"
      :publisher="publisher.name"
      :as-admin="false"
      :disabled="!session.canPublish"
    />
  </div>
</template>
