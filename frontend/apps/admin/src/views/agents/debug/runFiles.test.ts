import { describe, expect, it } from 'vitest';
import {
  fileOutputsOf,
  isHttpUrl,
  isRunFile,
  outputsWithout,
  runFilesOf,
  skippedFilesOf,
} from './runFiles';

const DOC = { id: 'rf_1', name: 'weekly.docx', mime_type: 'application/msword', size: 12_600 };
const COVER = { id: 'rf_2', name: 'cover.png', mime_type: 'image/png', size: 0 };

describe('run files', () => {
  it('tells a file value from other objects', () => {
    expect(isRunFile(DOC)).toBe(true);
    expect(isRunFile(COVER)).toBe(true);
    const others = [
      null,
      'rf_1',
      [DOC],
      { ...DOC, id: 'doc_1' },
      { ...DOC, name: null },
      { ...DOC, mime_type: undefined },
      { ...DOC, size: '12600' },
    ];
    expect(others.map(isRunFile)).toEqual(others.map(() => false));
  });

  it('takes one file or a non-empty list of files', () => {
    expect(runFilesOf(DOC)).toEqual([DOC]);
    expect(runFilesOf([DOC, COVER])).toEqual([DOC, COVER]);
    expect(runFilesOf([])).toBeNull();
    expect(runFilesOf([DOC, 'x'])).toBeNull();
    expect(runFilesOf('[{"id": "rf_1"')).toBeNull();
  });

  it('splits outputs into files and the rest', () => {
    const outputs = { text: '好了', files: [DOC], report: COVER, items: [1] };
    const files = fileOutputsOf(outputs);
    expect(files).toEqual([
      { name: 'files', files: [DOC] },
      { name: 'report', files: [COVER] },
    ]);
    expect(outputsWithout(outputs, files)).toEqual({ text: '好了', items: [1] });
    // 预览里太长、只剩文本的一项，按名字一样去掉
    expect(outputsWithout({ text: '好了', files: '[{"id' }, files)).toEqual({ text: '好了' });
    expect(outputsWithout({ files: [DOC] }, files)).toBeNull();
    expect(outputsWithout('整个被截断的文本', files)).toBe('整个被截断的文本');
    expect(outputsWithout({ files: [] }, [])).toEqual({ files: [] });
    expect(fileOutputsOf(null)).toEqual([]);
  });

  it('reads how many files were not saved', () => {
    expect(skippedFilesOf({ files_skipped: 3 })).toBe(3);
    expect(skippedFilesOf({})).toBe(0);
    expect(skippedFilesOf(null)).toBe(0);
  });

  it('opens only http and https links', () => {
    expect(isHttpUrl('https://files.example.com/a?sig=1')).toBe(true);
    expect(isHttpUrl('http://127.0.0.1:9000/a')).toBe(true);
    expect(isHttpUrl('javascript:void(0)')).toBe(false);
    expect(isHttpUrl('data:text/html,x')).toBe(false);
    expect(isHttpUrl('/runs/a')).toBe(false);
  });
});
