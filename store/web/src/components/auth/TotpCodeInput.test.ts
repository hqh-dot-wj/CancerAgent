import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import { h, nextTick, ref } from 'vue';
import { i18n } from '@/plugins/i18n';
import TotpCodeInput from './TotpCodeInput.vue';

function mountInput() {
  const code = ref('');
  const update = (next: string) => void (code.value = next);
  const wrapper = mount(
    () => h(TotpCodeInput, { modelValue: code.value, 'onUpdate:modelValue': update }),
    { global: { plugins: [i18n] } },
  );
  return { code, input: wrapper.get('input').element };
}

/** 照浏览器的样子粘贴：有 maxlength 的，先按它截断，再触发 input */
async function paste(input: HTMLInputElement, text: string): Promise<void> {
  input.value = input.maxLength < 0 ? text : text.slice(0, input.maxLength);
  input.dispatchEvent(new Event('input'));
  await nextTick();
}

describe('TotpCodeInput', () => {
  it.each([
    ['验证器里复制出来的，中间有空格', '123 456'],
    ['前后带空格、换行', ' 123456\n'],
    ['多出来的', '1234567'],
  ])('粘贴%s：去掉不是数字的，留六位', async (_, text) => {
    const { code, input } = mountInput();
    await paste(input, text);
    expect(code.value).toBe('123456');
    expect(input.value).toBe('123456');
  });

  it('满六位以后再输入，不再变长', async () => {
    const { code, input } = mountInput();
    await paste(input, '123456');
    await paste(input, '1234569');
    expect(code.value).toBe('123456');
    expect(input.value).toBe('123456');
  });
});
