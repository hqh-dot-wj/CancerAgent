<script setup lang="ts">
import { Close, Plus } from '@element-plus/icons-vue';
import { ElButton, ElFormItem, ElInput } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { updateModel } from '../shared/useFieldModels';
import {
  emptyHeader,
  HEADER_NAME_MAX_LENGTH,
  HEADER_VALUE_MAX_LENGTH,
  type HeaderRow,
  sanitizeHeaderName,
} from './headers';

defineOptions({ name: 'HeaderListEditor' });

/**
 * 自定义请求头：每行名称 + 值（值按密钥处理，用密码框）。列表为空时也显示一行空的，
 * 在里面输入就成了第一项。名称只能填 HTTP 头允许的字符，输入时去掉其余的。
 * 编辑时 storedNames 是已保存的请求头：值不回显，占位用圆点表示已有值。
 */
const props = withDefaults(
  defineProps<{
    required?: boolean;
    error?: string;
    storedNames?: readonly string[];
  }>(),
  { required: false, error: '', storedNames: () => [] },
);

const STORED_MASK = '••••••';

const model = defineModel<HeaderRow[]>({ required: true });

const { t } = useI18n();
const rows = computed(() => shownRows(model.value));

function shownRows(list: HeaderRow[]): HeaderRow[] {
  return list.length > 0 ? list : [emptyHeader()];
}

function setRow(index: number, change: Partial<HeaderRow>): void {
  updateModel(model, (current) =>
    shownRows(current).map((row, position) => (position === index ? { ...row, ...change } : row)),
  );
}

function remove(index: number): void {
  updateModel(model, (current) => shownRows(current).filter((_, position) => position !== index));
}

function valuePlaceholder(row: HeaderRow): string {
  return props.storedNames.includes(row.name) ? STORED_MASK : t('models.providers.headers.value');
}

function add(): void {
  updateModel(model, (current) => [...shownRows(current), emptyHeader()]);
}
</script>

<template>
  <ElFormItem
    class="header-list"
    :label="t('models.providers.form.headers')"
    :required="required"
    :error="error"
  >
    <div class="header-list__rows">
      <div v-for="(row, index) in rows" :key="index" class="header-list__row">
        <ElInput
          :model-value="row.name"
          class="header-list__name"
          :name="`header_name_${index}`"
          :placeholder="t('models.providers.headers.name')"
          :aria-label="t('models.providers.headers.name')"
          :maxlength="HEADER_NAME_MAX_LENGTH"
          @update:model-value="setRow(index, { name: sanitizeHeaderName($event) })"
        />
        <ElInput
          :model-value="row.value"
          class="header-list__value"
          :name="`header_value_${index}`"
          type="password"
          show-password
          autocomplete="new-password"
          :placeholder="valuePlaceholder(row)"
          :aria-label="t('models.providers.headers.value')"
          :maxlength="HEADER_VALUE_MAX_LENGTH"
          @update:model-value="setRow(index, { value: $event })"
        />
        <ElButton
          link
          :icon="Close"
          :aria-label="t('models.providers.headers.remove')"
          @click="remove(index)"
        />
      </div>
      <ElButton class="header-list__add" link type="primary" :icon="Plus" @click="add">
        {{ t('models.providers.headers.add') }}
      </ElButton>
    </div>
  </ElFormItem>
</template>

<style scoped lang="scss">
.header-list {
  &__rows {
    display: flex;
    flex-direction: column;
    gap: 8px;
    width: 100%;
  }

  &__row {
    display: grid;
    grid-template-columns: minmax(0, 2fr) minmax(0, 3fr) auto;
    gap: 8px;
    align-items: center;
  }

  &__add {
    align-self: flex-start;
  }
}
</style>
