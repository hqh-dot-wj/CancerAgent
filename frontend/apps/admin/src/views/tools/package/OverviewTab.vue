<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { TopRight } from '@element-plus/icons-vue';
import { ElButton, ElIcon, ElLink, vLoading } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink } from 'vue-router';
import type { ToolOut } from '@/api/tools';
import EmptyState from '@/components/common/EmptyState.vue';
import { useToolStore } from '@/stores/toolStore';
import { toolProblemText } from '../problems';
import { externalUrl, storePackageRoute } from '../store/storeRoute';
import PermissionSummary from './PermissionSummary.vue';
import { useToolPackage } from './useToolPackage';

/**
 * 从仓库装的工具的「概览」（store-v1.md 12.2）：简介、包（启用了仓库时链接到仓库里的详情）、发布者、许可证、
 * 主页，旁边是当前版本的权限摘要。状态、吊销原因和当前版本在页头。
 */
defineOptions({ name: 'PackageOverviewTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const { t } = useI18n();
const toolStore = useToolStore();
const { detail, load, reload } = useToolPackage(() => props.tool);
/** 目录里已经没有这个包时（发布者为空），仓库里也就没有详情页了 */
const listed = computed(() => toolStore.enabled && Boolean(detail.value?.publisher));
const homepage = computed(() => externalUrl(detail.value?.homepage));
</script>

<template>
  <div v-loading="!detail && load.loading" class="package-overview">
    <template v-if="detail">
      <section class="package-overview__about">
        <p class="package-overview__summary">{{ detail.summary }}</p>
        <dl class="package-overview__facts">
          <dt>{{ t('toolPackage.overview.package') }}</dt>
          <dd>
            <RouterLink
              v-if="listed"
              class="package-overview__link"
              :to="storePackageRoute(detail.package_id)"
            >
              <code>{{ detail.package_id }}</code>
            </RouterLink>
            <code v-else>{{ detail.package_id }}</code>
          </dd>
          <dt>{{ t('toolPackage.overview.publisher') }}</dt>
          <dd>{{ detail.publisher?.display_name ?? EMPTY_VALUE }}</dd>
          <dt>{{ t('toolPackage.overview.license') }}</dt>
          <dd>{{ detail.license }}</dd>
          <template v-if="homepage">
            <dt>{{ t('toolPackage.overview.homepage') }}</dt>
            <dd>
              <ElLink
                class="package-overview__homepage"
                type="primary"
                :href="homepage"
                target="_blank"
                rel="noopener noreferrer"
              >
                {{ homepage }}
                <ElIcon><TopRight /></ElIcon>
              </ElLink>
            </dd>
          </template>
        </dl>
      </section>
      <section class="package-overview__permissions">
        <h3 class="package-overview__heading">{{ t('toolPackage.overview.permissions') }}</h3>
        <PermissionSummary
          :permissions="detail.permissions"
          :type="detail.type"
          :risk="detail.risk"
        />
      </section>
    </template>
    <EmptyState v-else-if="load.failed" :text="toolProblemText(load.error)">
      <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
    </EmptyState>
  </div>
</template>

<style scoped lang="scss">
.package-overview {
  display: flex;
  flex-wrap: wrap;
  gap: 24px;
  align-items: flex-start;
  min-height: 160px;

  &__about {
    flex: 1 1 360px;
    min-width: 0;
  }

  &__summary {
    margin: 0 0 16px;
    font-size: 14px;
    line-height: 22px;
    color: var(--ap-text-primary);
  }

  &__facts {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 10px 24px;
    margin: 0;
    font-size: 14px;
    line-height: 22px;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      min-width: 0;
      margin: 0;
      overflow-wrap: anywhere;
    }

    code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 13px;
    }
  }

  &__link {
    color: var(--el-color-primary);
    text-decoration: none;

    &:hover {
      text-decoration: underline;
    }
  }

  // 和上面几行的字重、基线一致
  &__homepage {
    font-weight: inherit;
    vertical-align: baseline;
  }

  &__permissions {
    flex: 1 1 360px;
    max-width: 560px;
    padding: 16px 20px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 8px;
  }

  &__heading {
    margin: 0 0 12px;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
    color: var(--ap-text-primary);
  }
}
</style>
