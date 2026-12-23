<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { setPublisherStatus } from '@/api/publishers';
import type { Publisher } from '@/api/types';
import ConfirmAction from '@/components/common/ConfirmAction.vue';

/** 停用、启用发布者的按钮，列表的行内和详情页的页头共用 */
defineProps<{
  publisher: Publisher;
  link?: boolean;
}>();

const emit = defineEmits<{
  changed: [publisher: Publisher];
}>();

const { t } = useI18n();

async function apply(publisher: Publisher): Promise<void> {
  const next = publisher.status === 'active' ? 'disabled' : 'active';
  emit('changed', await setPublisherStatus(publisher.name, next));
}
</script>

<template>
  <ConfirmAction
    v-if="publisher.status === 'active'"
    :label="t('publishers.disable')"
    :title="t('publishers.disableTitle', { name: publisher.display_name })"
    :message="t('publishers.disableWarning')"
    type="danger"
    :link="link"
    @confirm="apply(publisher)"
  />
  <ConfirmAction
    v-else
    :label="t('publishers.enable')"
    :title="t('publishers.enableTitle', { name: publisher.display_name })"
    :message="t('publishers.enableWarning')"
    type="primary"
    :link="link"
    @confirm="apply(publisher)"
  />
</template>
