import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { listEmbeddingSpaces, listModels, listRoutes, updateModel } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  dialog,
  expand,
  inputNamed,
  messageTexts,
  model,
  optionTexts,
  pickOption,
  preset,
  problem,
  provider,
  typeNumber,
} from '../shared/fixtures';
import ModelEditDialog from './ModelEditDialog.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  updateModel: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const CONFLICT = 409;

const chat = model('m1', {
  display_name: '千问 Plus',
  model_name: 'qwen-plus',
  provider_id: 'prv_1',
  protocol_override: 'openai_responses',
  long_context_upgrade_model_id: 'm2',
  default_params: { temperature: 0.3 },
  pricing: { input_per_1m_cny: 0.8, output_per_1m_cny: 2, unit_price_cny: 0, unit_scale: 1 },
  rate_limits: { rpm: 600 },
});
const long = model('m2', { display_name: '千问 Long', model_name: 'qwen-long' });
const embed = model('e1', {
  category: 'embedding',
  display_name: '向量 v4',
  default_params: { dims: 1024 },
});

async function open(target = chat): Promise<HTMLElement> {
  mount(
    ModelEditDialog,
    {
      modelValue: true,
      model: target,
      providers: [provider('prv_1', { name: '百炼' })],
      presets: [preset('qwen')],
      models: [chat, long, embed],
    },
    MANAGER,
  );
  await flush();
  return dialog();
}

/** ElSelect 的清空图标要悬停时才出现 */
async function clearSelect(select: Element | null): Promise<void> {
  select?.dispatchEvent(new MouseEvent('mouseenter'));
  await flush();
  select?.querySelector<HTMLElement>('.el-select__clear')?.click();
  await flush();
}

function save(box: HTMLElement): HTMLButtonElement | undefined {
  return findByText('保存', 'button', box) as HTMLButtonElement | undefined;
}

describe('ModelEditDialog', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([chat, long, embed]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(updateModel).mockReset().mockResolvedValue(chat);
  });

  afterEach(unmountAll);

  it('shows provider, category and model name read-only and starts with nothing to save', async () => {
    const box = await open();

    expect(box.querySelector('.el-dialog__title')?.textContent).toBe('编辑模型');
    expect(inputNamed('model_name', box).value).toBe('qwen-plus');
    expect(inputNamed('model_name', box).disabled).toBe(true);
    expect(box.querySelector('.model-form__provider .is-disabled')).not.toBeNull();
    expect(box.querySelector('.model-form__category .is-disabled')).not.toBeNull();
    expect(box.querySelector('.model-form__template')).toBeNull();
    expect(inputNamed('display_name', box).value).toBe('千问 Plus');
    expect(save(box)?.hasAttribute('disabled')).toBe(true);
  });

  it('submits only the fields that changed', async () => {
    const box = await open();
    typeInto(inputNamed('display_name', box), '千问 Plus 新版');
    await expand(box, '单价');
    await typeNumber(inputNamed('output_per_1m_cny', box), '3');
    await flush();
    save(box)?.click();
    await flush();

    expect(updateModel).toHaveBeenCalledWith('m1', {
      display_name: '千问 Plus 新版',
      pricing: { input_per_1m_cny: 0.8, output_per_1m_cny: 3, unit_price_cny: 0, unit_scale: 1 },
    });
    await vi.waitFor(() => expect(messageTexts()).toContain('已保存'));
  });

  it('says next to the prices that they only affect later calls', async () => {
    const box = await open();
    await expand(box, '单价');

    expect(box.querySelector('.model-form__hint')?.textContent).toBe('只影响之后的调用');
  });

  it('sends null when an upgrade model or the protocol override is cleared', async () => {
    const box = await open();
    await expand(box, '高级');
    const upgrade = box.querySelector('.model-form__long-context');
    expect(optionTexts(upgrade)).not.toContain('千问 Plus · qwen-plus');
    await clearSelect(upgrade);
    await clearSelect(box.querySelector('.model-form__protocol'));
    save(box)?.click();
    await flush();

    expect(updateModel).toHaveBeenCalledWith('m1', {
      long_context_upgrade_model_id: null,
      protocol_override: null,
    });
  });

  it('changes the tier without touching the other fields', async () => {
    const box = await open();
    await expand(box, '高级');
    await pickOption(box.querySelector('.model-form__tier'), '旗舰');
    save(box)?.click();
    await flush();

    expect(updateModel).toHaveBeenCalledWith('m1', { tier: 'flagship' });
  });

  it('puts the locked-dimensions error under the default params', async () => {
    vi.mocked(updateModel).mockRejectedValue(problem('MODEL_HUB_FIELD_LOCKED', CONFLICT));
    const box = await open(embed);
    await expand(box, '高级');
    typeInto(inputNamed('default_params', box), '{"dims": 768}');
    await flush();
    save(box)?.click();

    const field = inputNamed('default_params', box).closest('.el-form-item');
    await vi.waitFor(() => expect(field?.textContent).toContain('已被向量空间使用，不能改维度'));
    expect(updateModel).toHaveBeenCalledWith('e1', { default_params: { dims: 768 } });
  });

  it('checks the JSON before saving', async () => {
    const box = await open();
    await expand(box, '高级');
    typeInto(inputNamed('api_options', box), '{"x": ');
    await flush();
    save(box)?.click();

    await vi.waitFor(() => expect(box.textContent).toContain('不是有效的 JSON'));
    expect(updateModel).not.toHaveBeenCalled();
  });
});
