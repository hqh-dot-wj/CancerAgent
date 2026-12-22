import { computed, reactive, type Ref, toRaw } from 'vue';

/**
 * 每次改动从哪个表单对象派生出了哪个新对象。父组件的新值要等下一次渲染才回到子组件的
 * model，同一轮里接着改（同一个子组件连改几项，或几个子组件各改一项）时，顺着这里找到
 * 最新的对象再改，前面的改动就不会被覆盖。键是原始对象（toRaw），用完自动回收。
 */
const successors = new WeakMap<object, object>();

function newest<T extends object>(value: T): T {
  let current: object = toRaw(value);
  for (let next = successors.get(current); next; next = successors.get(current)) {
    current = next;
  }
  return current as T;
}

/**
 * 基于最新的值改 model（对象或数组都行）：fn 拿到最新值、返回新值。
 * 同一轮里连着改几次，后一次拿到的是前一次的结果，而不是还没回到 model 的旧值。
 */
export function updateModel<T extends object>(model: Ref<T>, fn: (current: T) => T): void {
  const base = newest(model.value);
  const next = fn(base);
  successors.set(base, next);
  model.value = next;
}

/** 要改的几项；也可以是函数，拿最新的表单算出要改的项（如 withTemplate） */
export type FieldChange<T> = Partial<T> | ((current: T) => Partial<T>);

/**
 * 表单分成几个字段组件时用：父组件 v-model 传整个表单对象，子组件用它把对象拆成
 * 每个字段一个可写 computed，模板里直接写 v-model="fields.name"。
 * 写入时给出新对象，不改父组件的对象；patch 一次改几项（如选预设后带出一组默认值）。
 */
export function useFieldModels<T extends object>(
  model: Ref<T>,
): { fields: T; patch: (change: FieldChange<T>) => void } {
  function patch(change: FieldChange<T>): void {
    updateModel(model, (current) => ({
      ...current,
      ...(typeof change === 'function' ? change(current) : change),
    }));
  }

  const keys = Object.keys(model.value) as (keyof T)[];
  const entries = keys.map((key) => [
    key,
    computed({
      get: () => model.value[key],
      set: (value: T[keyof T]) => patch({ [key]: value } as Partial<T>),
    }),
  ]);
  // reactive 会把里面的 computed 解包，读写 fields.x 就是读写 model.value.x
  const fields = reactive(Object.fromEntries(entries)) as unknown as T;
  return { fields, patch };
}
