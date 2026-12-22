import { afterEach, describe, expect, it } from 'vitest';
import {
  defineComponent,
  type FunctionalComponent,
  h,
  nextTick,
  onMounted,
  type Ref,
  ref,
  useModel,
} from 'vue';
import { flush, mount, unmountAll } from '@/testing';
import { useFieldModels } from './useFieldModels';

interface Pair {
  a: number;
  b: number;
}

/** 挂载后在同一轮里改 writes 里的字段 */
const Child = defineComponent({
  props: {
    modelValue: { type: Object as () => Pair, required: true },
    writes: { type: Object as () => Partial<Pair>, required: true },
  },
  emits: ['update:modelValue'],
  setup(props) {
    const model = useModel(props, 'modelValue');
    const { fields } = useFieldModels(model);
    onMounted(() => {
      for (const [key, value] of Object.entries(props.writes)) {
        fields[key as keyof Pair] = value;
      }
    });
    return () => h('span', { class: 'pair' }, `${fields.a},${fields.b}`);
  },
});

/** 父组件（函数式）持有表单，几个子组件 v-model 同一个对象 */
function parentOf(state: Ref<Pair>, writes: Partial<Pair>[]): FunctionalComponent {
  return () =>
    writes.map((write) =>
      h(Child, {
        modelValue: state.value,
        writes: write,
        'onUpdate:modelValue': (value: Pair) => {
          state.value = value;
        },
      }),
    );
}

describe('useFieldModels', () => {
  afterEach(unmountAll);

  it('keeps every field written in the same tick and never mutates the parent object', async () => {
    const original: Pair = { a: 0, b: 0 };
    const state = ref<Pair>(original);
    const { root } = mount(parentOf(state, [{ a: 1, b: 2 }]), {});
    await flush();
    await nextTick();

    expect(state.value).toEqual({ a: 1, b: 2 });
    expect(original).toEqual({ a: 0, b: 0 });
    expect(root.querySelector('.pair')?.textContent).toBe('1,2');
  });

  it('keeps the writes of two fields components in the same tick', async () => {
    const state = ref<Pair>({ a: 0, b: 0 });
    const { root } = mount(parentOf(state, [{ a: 1 }, { b: 2 }]), {});
    await flush();
    await nextTick();

    expect(state.value).toEqual({ a: 1, b: 2 });
    expect([...root.querySelectorAll('.pair')].map((item) => item.textContent)).toEqual([
      '1,2',
      '1,2',
    ]);
  });
});
