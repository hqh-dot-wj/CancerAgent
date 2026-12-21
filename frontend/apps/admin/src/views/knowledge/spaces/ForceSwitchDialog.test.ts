import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type MigrationOut, switchMigration } from '@/api/knowledgeSpaces';
import type { EmbeddingSpaceOut } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import ForceSwitchDialog from './ForceSwitchDialog.vue';

vi.mock('@/api/knowledgeSpaces', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeSpaces')>()),
  switchMigration: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn().mockResolvedValue([]),
  listRoutes: vi.fn().mockResolvedValue([]),
  listEmbeddingSpaces: vi
    .fn()
    .mockResolvedValue([
      { id: 2, name: '新空间', dims: 1536, vector_type: 'halfvec' },
    ] as EmbeddingSpaceOut[]),
}));

const failing = {
  id: 'm1',
  kb_id: 'kb1',
  from_space_id: 1,
  to_space_id: 2,
  status: 'ready',
  eval_passed: false,
  eval_report: {
    metrics: {
      max_drop: 0.02,
      old: { recall_at_5: 0.8, mrr: 0.7 },
      new: { recall_at_5: 0.79, mrr: 0.6 },
    },
  },
} as unknown as MigrationOut;

async function open() {
  const onActed = vi.fn();
  const mounted = mount(
    ForceSwitchDialog,
    {
      modelValue: false,
      kbId: 'kb1',
      migration: failing,
      onActed,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    { permissions: ['model.read'] },
  );
  await flush();
  mounted.props.modelValue = true;
  await flush();
  return { ...mounted, onActed };
}

function reasonInput(): HTMLTextAreaElement {
  return document.querySelector('textarea[name="force_reason"]') as HTMLTextAreaElement;
}

function submitButton(): HTMLButtonElement {
  const dialog = document.querySelector('.el-dialog') as HTMLElement;
  return findByText('强制切换', 'button', dialog) as HTMLButtonElement;
}

function dialogText(): string {
  return document.querySelector('.el-dialog')?.textContent ?? '';
}

describe('ForceSwitchDialog', () => {
  beforeEach(() => {
    vi.mocked(switchMigration).mockReset();
  });

  afterEach(unmountAll);

  it('lists the old and new metrics, marking the one that dropped too far', async () => {
    await open();

    expect(dialogText()).toContain('检索将改用「新空间」的向量');
    const rows = [...document.querySelectorAll('.migration-eval__row')].map((row) =>
      row.textContent?.replace(/\s+/g, ''),
    );
    expect(rows).toEqual(['Recall@50.800→0.790', 'MRR0.700→0.600']);
    const tags = [...document.querySelectorAll('.migration-eval .el-tag')];
    expect(tags.map((tag) => tag.className.includes('el-tag--danger'))).toEqual([false, true]);
  });

  it('leaves the length limits to the input and enables submit from 5 characters', async () => {
    await open();

    expect(reasonInput().getAttribute('minlength')).toBe('5');
    expect(reasonInput().getAttribute('maxlength')).toBe('500');
    expect(submitButton().disabled).toBe(true);
    typeInto(reasonInput(), '  四个字符  ');
    await flush();
    expect(submitButton().disabled).toBe(true);
    typeInto(reasonInput(), '新模型更便宜');
    await flush();
    expect(submitButton().disabled).toBe(false);
  });

  it('switches with the trimmed reason and closes', async () => {
    vi.mocked(switchMigration).mockResolvedValue({ ...failing, status: 'switched' });
    const { props, onActed } = await open();

    typeInto(reasonInput(), '  新模型更便宜，指标可接受  ');
    await flush();
    submitButton().click();
    await vi.waitFor(() => expect(onActed).toHaveBeenCalledTimes(1));

    expect(switchMigration).toHaveBeenCalledWith('kb1', 'm1', '新模型更便宜，指标可接受');
    expect(props.modelValue).toBe(false);
  });

  it('rejects invisible characters before calling the backend', async () => {
    await open();

    typeInto(reasonInput(), '新模型\u200b更便宜');
    await flush();
    submitButton().click();

    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '不能包含不可见字符或控制字符',
      ),
    );
    expect(switchMigration).not.toHaveBeenCalled();
  });

  it('keeps the dialog open with the reason when the switch fails', async () => {
    vi.mocked(switchMigration).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '',
        status: 409,
        code: 'SPACE_MIGRATION_INCOMPLETE',
      }),
    );
    const { props, onActed } = await open();

    typeInto(reasonInput(), '新模型更便宜');
    await flush();
    submitButton().click();
    await vi.waitFor(() => expect(onActed).toHaveBeenCalledTimes(1));

    expect(dialogText()).toContain('还有分块缺向量，暂时不能操作');
    expect(props.modelValue).toBe(true);
  });
});
