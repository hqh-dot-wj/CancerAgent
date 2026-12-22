import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createModel, type ModelCreateIn } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  dialog,
  expand,
  formItem,
  formLabels,
  inputNamed,
  messageTexts,
  model,
  optionTexts,
  pickOption,
  preset,
  problem,
  provider,
  template,
  typeNumber,
} from '../shared/fixtures';
import ModelCreateDialog from './ModelCreateDialog.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  createModel: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };

const providers = [
  provider('prv_1', { name: '百炼', preset_key: 'qwen', embed_protocol: 'openai_compat' }),
  provider('prv_2', { name: '百度', preset_key: 'baidu-aip', chat_protocol: 'baidu_doc_parse' }),
];
const presets = [
  preset('qwen', {
    recommended_models: [
      template('text-embedding-v4', {
        display_name: '通用向量 v4',
        category: 'embedding',
        default_dims: 1536,
      }),
    ],
  }),
  preset('baidu-aip', {
    recommended_models: [
      template('paddle-vl', { display_name: 'PaddleOCR-VL', category: 'ocr_doc' }),
    ],
  }),
];
const models = [
  model('m-long', { display_name: '长文', model_name: 'qwen-long' }),
  model('m-vl', { display_name: '看图', model_name: 'qwen-vl', capabilities: ['vision'] }),
  model('m-off', { display_name: '停用', capabilities: ['vision'], status: 'disabled' }),
  model('m-ocr', { display_name: 'OCR', category: 'ocr_doc', capabilities: ['vision'] }),
];

async function open(): Promise<HTMLElement> {
  mount(ModelCreateDialog, { modelValue: true, providers, presets, models }, MANAGER);
  await flush();
  return dialog();
}

function pricingLabels(box: HTMLElement): string[] {
  return formLabels(box.querySelector('.model-pricing') as HTMLElement);
}

/** 选供应商、类别，填模型名和显示名 */
async function fillBasics(box: HTMLElement, owner: string, category: string): Promise<void> {
  await pickOption(box.querySelector('.model-form__provider'), owner);
  await pickOption(box.querySelector('.model-form__category'), category);
  typeInto(inputNamed('model_name', box), 'qwen3.7-plus');
  typeInto(inputNamed('display_name', box), '千问 3.7 Plus');
  await flush();
}

async function submitted(box: HTMLElement): Promise<ModelCreateIn> {
  findByText('新建', 'button', box)?.click();
  await vi.waitFor(() => expect(createModel).toHaveBeenCalled());
  return vi.mocked(createModel).mock.calls[0]?.[0] as ModelCreateIn;
}

describe('ModelCreateDialog', () => {
  beforeEach(() => {
    vi.mocked(createModel).mockReset().mockResolvedValue(model('m-new'));
  });

  afterEach(unmountAll);

  it('lists the prices each category is billed by, with the unit in the label', async () => {
    const box = await open();
    await expand(box, '单价');
    await fillBasics(box, '百炼', '对话');
    expect(pricingLabels(box)).toEqual([
      '输入（元/百万 Token）',
      '输出（元/百万 Token）',
      '缓存输入（元/百万 Token）',
      '思考（元/百万 Token）',
    ]);
    await typeNumber(inputNamed('input_per_1m_cny', box), '2');
    expect(inputNamed('cached_input_per_1m_cny', box).placeholder).toBe('2');

    await pickOption(box.querySelector('.model-form__category'), '文档解析');
    expect(pricingLabels(box)).toEqual([
      '单价（元/页）',
      '输入（元/百万 Token）',
      '输出（元/百万 Token）',
      '计价步长（页）',
    ]);

    await pickOption(box.querySelector('.model-form__category'), '语音合成');
    expect(pricingLabels(box)).toEqual(['单价（元/字符）', '计价步长（字符）']);
    await typeNumber(inputNamed('unit_scale', box), '10000');
    expect(pricingLabels(box)[0]).toBe('单价（元/10000 字符）');
  });

  it('sends the page price of an OCR model picked from the recommendations', async () => {
    const box = await open();
    await pickOption(box.querySelector('.model-form__provider'), '百度');
    await pickOption(box.querySelector('.model-form__template'), 'PaddleOCR-VL · paddle-vl');
    await typeNumber(inputNamed('unit_price_cny', box), '0.05');

    const body = await submitted(box);
    expect(body.category).toBe('ocr_doc');
    expect(body.pricing).toEqual({
      input_per_1m_cny: 0,
      output_per_1m_cny: 0,
      unit_price_cny: 0.05,
      unit_scale: 1,
    });
  });

  it('sends token prices, leaves an empty cached price out and adds the rate limits', async () => {
    const box = await open();
    await fillBasics(box, '百炼', '对话');
    await typeNumber(inputNamed('input_per_1m_cny', box), '2');
    await typeNumber(inputNamed('output_per_1m_cny', box), '8');
    await typeNumber(inputNamed('reasoning_per_1m_cny', box), '16');
    await expand(box, '限制');
    await typeNumber(inputNamed('rpm', box), '60');
    await typeNumber(inputNamed('burst', box), '5');

    const body = await submitted(box);
    expect(body.pricing).toEqual({
      input_per_1m_cny: 2,
      output_per_1m_cny: 8,
      reasoning_per_1m_cny: 16,
      unit_price_cny: 0,
      unit_scale: 1,
    });
    expect(body.rate_limits).toEqual({ rpm: 60, burst: 5 });
    expect(body.default_params).toEqual({});
  });

  it('offers enabled chat models as upgrades, vision ones only for the vision upgrade', async () => {
    const box = await open();
    await fillBasics(box, '百炼', '对话');
    await expand(box, '高级');
    const long = box.querySelector('.model-form__long-context');
    const vision = box.querySelector('.model-form__vision');
    expect(optionTexts(long)).toEqual(['长文 · qwen-long', '看图 · qwen-vl']);
    expect(optionTexts(vision)).toEqual(['看图 · qwen-vl']);
    await pickOption(long, '长文 · qwen-long');
    await pickOption(vision, '看图 · qwen-vl');

    const body = await submitted(box);
    expect(body).toMatchObject({
      long_context_upgrade_model_id: 'm-long',
      vision_upgrade_model_id: 'm-vl',
    });

    await pickOption(box.querySelector('.model-form__category'), '重排');
    expect(box.querySelector('.model-form__long-context')).toBeNull();
    expect(box.querySelector('.model-form__vision')).toBeNull();
  });

  it('prefills dims from an embedding recommendation and checks the JSON before submitting', async () => {
    const box = await open();
    await pickOption(box.querySelector('.model-form__provider'), '百炼');
    await pickOption(box.querySelector('.model-form__template'), '通用向量 v4 · text-embedding-v4');
    expect(JSON.parse(inputNamed('default_params', box).value)).toEqual({ dims: 1536 });

    typeInto(inputNamed('default_params', box), '{"dims": ');
    await flush();
    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() =>
      expect(formItem(box, '默认参数')?.textContent).toContain('不是有效的 JSON'),
    );
    expect(createModel).not.toHaveBeenCalled();

    typeInto(inputNamed('default_params', box), '{"dims": 1024}');
    await flush();
    expect(formItem(box, '默认参数')?.textContent).not.toContain('不是有效的 JSON');
    const body = await submitted(box);
    expect(body.default_params).toEqual({ dims: 1024 });
  });

  it('overrides the protocol, showing the provider protocol when not overridden', async () => {
    const box = await open();
    await fillBasics(box, '百炼', '向量');
    const protocol = box.querySelector('.model-form__protocol');
    expect(protocol?.textContent).toContain('OpenAI 兼容');
    await pickOption(protocol, 'OpenAI Responses');

    const body = await submitted(box);
    expect(body.protocol_override).toBe('openai_responses');
  });

  it('shows a taken name under the model name and other errors as messages', async () => {
    vi.mocked(createModel)
      .mockRejectedValueOnce(problem('MODEL_NAME_CONFLICT', 409))
      .mockRejectedValueOnce(problem('MODEL_UPGRADE_TARGET_INVALID'));
    const box = await open();
    await fillBasics(box, '百炼', '对话');

    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() =>
      expect(formItem(box, '模型名')?.textContent).toContain('这个供应商下已有同名模型'),
    );
    typeInto(inputNamed('model_name', box), 'qwen3.7-max');
    await flush();
    expect(formItem(box, '模型名')?.textContent).not.toContain('这个供应商下已有同名模型');

    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() =>
      expect(messageTexts()).toContain('升级模型要是启用的对话模型，视觉升级还要有视觉能力'),
    );
  });
});
