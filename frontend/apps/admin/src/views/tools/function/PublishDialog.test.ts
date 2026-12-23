import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getFunctionVersion, publishFunction } from '@/api/toolFunctions';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { dialog, inputNamed, messageTexts } from '../../models/shared/fixtures';
import { toolProblem } from '../fixtures';
import { functionDraft, functionVersion, issuesProblem } from './functionFixtures';
import PublishDialog from './PublishDialog.vue';

vi.mock('@/api/toolFunctions', async (original) => ({
  ...(await original<typeof import('@/api/toolFunctions')>()),
  getFunctionVersion: vi.fn(),
  publishFunction: vi.fn(),
}));

type Draft = ReturnType<typeof functionDraft>;

function open(draft: Draft, currentVersionId: string | null = 'fnv_2') {
  const onPublished = vi.fn();
  const onRejected = vi.fn();
  const mounted = mount(PublishDialog, {
    modelValue: true,
    'onUpdate:modelValue': (value: boolean) => {
      mounted.props.modelValue = value;
    },
    draft,
    currentVersionId,
    onPublished,
    onRejected,
  });
  return { ...mounted, onPublished, onRejected };
}

function publishButton(): HTMLButtonElement {
  return findByText('发布', 'button', dialog()) as HTMLButtonElement;
}

function sectionLabels(): string[] {
  return [...dialog().querySelectorAll('.publish-dialog__label')].map(
    (label) => label.textContent?.trim() ?? '',
  );
}

describe('PublishDialog', () => {
  beforeEach(() => {
    vi.mocked(getFunctionVersion).mockReset().mockResolvedValue(functionVersion(2));
    vi.mocked(publishFunction).mockReset().mockResolvedValue(functionVersion(3));
  });

  afterEach(unmountAll);

  it('shows what changed against the current version and publishes with the note', async () => {
    const draft = functionDraft({ description: '新的说明', current_version_id: 'fnv_2' });
    const { onPublished, props } = open(draft);
    await vi.waitFor(() => expect(sectionLabels()).toEqual(['说明']));
    expect(getFunctionVersion).toHaveBeenCalledWith('fn1', 'fnv_2', expect.any(AbortSignal));
    expect(dialog().querySelector('.operation-diff__line--added')?.textContent).toContain(
      '新的说明',
    );

    typeInto(inputNamed('note'), '  改了说明  ');
    await flush();
    publishButton().click();

    await vi.waitFor(() => expect(onPublished).toHaveBeenCalledWith(functionVersion(3)));
    expect(publishFunction).toHaveBeenCalledWith(
      expect.objectContaining({ tool_id: 'fn1', etag: 'W/"draft-1"' }),
      { note: '改了说明' },
    );
    expect(messageTexts()).toContain('已发布 v3');
    expect(props.modelValue).toBe(false);
  });

  it('cannot publish a draft that equals the current version', async () => {
    open(functionDraft());
    await vi.waitFor(() => expect(dialog().textContent).toContain('和当前版本相同'));
    expect(publishButton().disabled).toBe(true);
  });

  it('says calls stop asking once the side effect is turned off', async () => {
    open(functionDraft({ side_effect: false }));
    await vi.waitFor(() => expect(sectionLabels()).toEqual(['有副作用']));
    expect(dialog().querySelector('.publish-dialog__hint')?.textContent?.trim()).toBe(
      '调用「upper」前不再询问用户',
    );
  });

  it('compares against nothing before the first release', async () => {
    vi.mocked(publishFunction).mockResolvedValue(functionVersion(1));
    const { onPublished } = open(functionDraft({ side_effect: false }), null);
    await flush();
    expect(getFunctionVersion).not.toHaveBeenCalled();
    expect(sectionLabels()).toContain('代码');
    expect(dialog().querySelector('.publish-dialog__hint')).toBeNull();
    publishButton().click();
    await vi.waitFor(() => expect(onPublished).toHaveBeenCalled());
    expect(publishFunction).toHaveBeenCalledWith(expect.anything(), {});
    expect(messageTexts()).toContain('已发布 v1');
  });

  it('hands the issues back to the code tab and keeps other errors in the dialog', async () => {
    const draft = functionDraft({ description: '新的说明' });
    const mismatch = issuesProblem('FUNCTION_SIGNATURE_MISMATCH', [
      { path: '/input_schema/required', message: '少了 text' },
    ]);
    vi.mocked(publishFunction)
      .mockRejectedValueOnce(toolProblem('EXECUTOR_UNAVAILABLE', 503))
      .mockRejectedValueOnce(mismatch);
    const { onRejected, props } = open(draft);
    await vi.waitFor(() => expect(publishButton().disabled).toBe(false));

    publishButton().click();
    await vi.waitFor(() =>
      expect(dialog().querySelector('.publish-dialog__error')?.textContent).toBe(
        '执行服务暂时不可用',
      ),
    );
    expect(props.modelValue).toBe(true);

    publishButton().click();
    await vi.waitFor(() => expect(onRejected).toHaveBeenCalledWith(mismatch));
    expect(props.modelValue).toBe(false);
  });

  it('shows why the current version could not be loaded, and still lets you publish', async () => {
    vi.mocked(getFunctionVersion).mockRejectedValue(toolProblem('FUNCTION_VERSION_NOT_FOUND', 404));
    open(functionDraft({ description: '新的说明' }));
    await vi.waitFor(() => expect(dialog().textContent).toContain('版本不存在'));
    expect(sectionLabels()).toEqual([]);
    expect(publishButton().disabled).toBe(false);
  });
});
