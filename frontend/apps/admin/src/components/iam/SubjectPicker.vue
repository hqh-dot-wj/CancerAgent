<script setup lang="ts">
import { ElOption, ElSelect, type SelectInstance } from 'element-plus';
import { computed, nextTick, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { searchDirectory, type SearchableSubjectType, type SubjectOut } from '@/api/directory';
import { type SubjectSearcher, useSubjectSearch } from '@/composables/useSubjectSearch';
import SubjectLabel from './SubjectLabel.vue';
import {
  everyoneMatches,
  everyoneSubject,
  mergeSubjectOptions,
  searchTypeOf,
  subjectKey,
  subjectsFromValue,
  type SubjectRef,
} from './subject';

defineOptions({ name: 'SubjectPicker' });

/**
 * 选用户 / 部门（/ 全员）。v-model 始终是主体数组：单选时最多一个元素。
 * 默认走选人接口：调用方在没有 iam.directory.read 时不渲染本组件；
 * 页面已有别的读权限时可以传 searcher 换数据源（如用户页用用户列表接口）。
 * allowEveryone 只在有 iam.grant.everyone 时打开。
 */
const props = withDefaults(
  defineProps<{
    types?: SearchableSubjectType[];
    allowEveryone?: boolean;
    multiple?: boolean;
    /** 不能再选的主体，如已有授权、已是成员 */
    exclude?: SubjectRef[];
    placeholder?: string;
    disabled?: boolean;
    /** 搜索数据源，默认是选人接口 */
    searcher?: SubjectSearcher;
  }>(),
  {
    types: () => ['user', 'group'],
    allowEveryone: false,
    multiple: false,
    exclude: () => [],
    placeholder: undefined,
    disabled: false,
    searcher: searchDirectory,
  },
);

const model = defineModel<SubjectOut[]>({ required: true });

/** 多选时输入框里最多直接显示几个标签，其余收进「+N」 */
const MAX_VISIBLE_TAGS = 3;

const { t, locale } = useI18n();
const { found, loading, failed, search } = useSubjectSearch((query, signal) =>
  props.searcher(query, signal),
);
const keyword = ref('');

const everyone = computed(() => {
  const subject = everyoneSubject(t('iam.subject.types.everyone'));
  return props.allowEveryone && everyoneMatches(subject.name, keyword.value) ? subject : undefined;
});

const allowedTypes = computed(() => new Set<string>(props.types));

const options = computed(() =>
  mergeSubjectOptions({
    found: found.value.filter((subject) => allowedTypes.value.has(subject.subject_type)),
    selected: model.value,
    excluded: new Set(props.exclude.map(subjectKey)),
    everyone: everyone.value,
  }),
);

const selectRef = ref<SelectInstance>();

const selection = computed<string | string[]>(() => {
  const keys = model.value.map(subjectKey);
  return props.multiple ? keys : (keys[0] ?? '');
});

/**
 * 多选时 Element Plus 选中后不收起下拉，会一直盖住弹窗底部的按钮：每加一个就收起。
 * blur 先收起下拉、下一拍才让输入框失焦，随后把焦点放回来，接着输入就能搜下一个。
 */
async function collapseAfterPick(): Promise<void> {
  selectRef.value?.blur();
  await nextTick();
  selectRef.value?.focus();
}

function onSelect(value: string | string[]): void {
  const added = Array.isArray(value) && value.length > model.value.length;
  model.value = subjectsFromValue(value, options.value);
  if (props.multiple && added) {
    void collapseAfterPick();
  }
}

const placeholderText = computed(() => {
  if (props.placeholder) {
    return props.placeholder;
  }
  const names = props.types.map((type) => t(`iam.subject.types.${type}`));
  if (props.allowEveryone) {
    names.push(t('iam.subject.types.everyone'));
  }
  return new Intl.ListFormat(locale.value, { type: 'disjunction' }).format(names);
});

const emptyText = computed(() =>
  failed.value ? t('common.loadFailed') : t('iam.subject.noMatch'),
);

function onSearch(query: string): void {
  keyword.value = query;
  void search(query, searchTypeOf(props.types));
}
</script>

<template>
  <ElSelect
    ref="selectRef"
    :model-value="selection"
    class="subject-picker"
    filterable
    remote
    remote-show-suffix
    clearable
    reserve-keyword
    collapse-tags
    collapse-tags-tooltip
    :max-collapse-tags="MAX_VISIBLE_TAGS"
    :remote-method="onSearch"
    :loading="loading"
    :multiple="multiple"
    :disabled="disabled"
    :placeholder="placeholderText"
    :aria-label="placeholderText"
    :no-data-text="emptyText"
    :no-match-text="emptyText"
    @update:model-value="onSelect"
  >
    <ElOption
      v-for="option in options"
      :key="subjectKey(option)"
      :value="subjectKey(option)"
      :label="option.name"
    >
      <SubjectLabel :subject="option" />
    </ElOption>
  </ElSelect>
</template>

<style scoped lang="scss">
.subject-picker {
  width: 100%;
}
</style>
