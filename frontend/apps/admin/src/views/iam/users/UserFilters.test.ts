import { afterEach, describe, expect, it, vi } from 'vitest';
import { INPUT_DEBOUNCE_MS } from '@/composables/useDebounced';
import { flush, mount, typeInto, unmountAll } from '@/testing';
import UserFilters from './UserFilters.vue';
import { emptyFilters, type UserFilterState } from './userForm';

function open() {
  const onUpdate = vi.fn<(value: UserFilterState) => void>();
  const mounted = mount(UserFilters, {
    modelValue: emptyFilters(),
    groups: [],
    roles: [],
    'onUpdate:modelValue': (value: UserFilterState) => {
      onUpdate(value);
      mounted.props.modelValue = value;
    },
  });
  return { ...mounted, onUpdate };
}

function keyword(): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(
    'input[aria-label="姓名、用户名或邮箱"]',
  ) as HTMLInputElement;
}

describe('UserFilters', () => {
  afterEach(unmountAll);

  it('searches after a short pause, with the keyword trimmed', async () => {
    const { onUpdate } = open();
    await flush();
    typeInto(keyword(), ' 爱');
    typeInto(keyword(), ' 爱丽 ');
    await flush();
    expect(onUpdate).not.toHaveBeenCalled();

    await vi.waitFor(() => expect(onUpdate).toHaveBeenCalledTimes(1));
    expect(onUpdate.mock.calls[0]?.[0]).toMatchObject({ q: '爱丽' });
  });

  it('searches at once on Enter and does not search again after the pause', async () => {
    const { onUpdate } = open();
    await flush();
    typeInto(keyword(), '爱丽丝');
    keyword().dispatchEvent(new Event('change', { bubbles: true }));
    await flush();
    expect(onUpdate).toHaveBeenCalledTimes(1);
    expect(onUpdate.mock.calls[0]?.[0]).toMatchObject({ q: '爱丽丝' });

    await new Promise((resolve) => setTimeout(resolve, INPUT_DEBOUNCE_MS + 50));
    expect(onUpdate).toHaveBeenCalledTimes(1);
  });
});
