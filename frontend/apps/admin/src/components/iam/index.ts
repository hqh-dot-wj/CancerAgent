/**
 * 用户与权限的共享组件：SubjectPicker、SubjectLabel、GroupTreeSelect 及其纯函数，由主控维护；
 * F2、F3 的页面组件放 views/iam/ 下，不要在这里新增导出，以免冲突。
 */
export { default as GroupTreeSelect } from './GroupTreeSelect.vue';
export { buildGroupTree, groupPath, subtreeIds, type GroupTreeNode } from './groupTree';
export { default as SubjectLabel } from './SubjectLabel.vue';
export { default as SubjectPicker } from './SubjectPicker.vue';
export {
  EVERYONE_ID,
  everyoneSubject,
  sameSubject,
  subjectKey,
  userBriefSubject,
  type SubjectRef,
  type UserBriefLike,
} from './subject';
