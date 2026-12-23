import { describe, expect, it } from 'vitest';
import type { FileEntry } from '@/api/types';
import { buildFileTree, type FileNode, pickFile } from './fileTree';

function filesOf(...paths: string[]): FileEntry[] {
  return paths.map((path) => ({ path, size: 1, is_text: true }));
}

/** 树写成缩进的文字，方便比较 */
function draw(nodes: readonly FileNode[], depth = 0): string[] {
  return nodes.flatMap((node) => [
    `${'  '.repeat(depth)}${node.label}${node.children ? '/' : ''}`,
    ...draw(node.children ?? [], depth + 1),
  ]);
}

describe('buildFileTree', () => {
  it('按路径分层，目录在前，同级按名称排', () => {
    const files = filesOf('manifest.json', 'src/b.py', 'src/lib/a.py', 'assets/icon.png', 'a.md');
    expect(draw(buildFileTree(files))).toEqual([
      'assets/',
      '  icon.png',
      'src/',
      '  lib/',
      '    a.py',
      '  b.py',
      'a.md',
      'manifest.json',
    ]);
  });

  it('文件节点的标识是完整路径，点了才知道打开哪个；目录的带斜杠，不会撞', () => {
    const [folder] = buildFileTree(filesOf('src/main.py'));
    expect(folder).toMatchObject({ key: 'src/', children: [{ key: 'src/main.py' }] });
    expect(folder?.file).toBeUndefined();
  });

  it('文件名里看不见的字符标出来', () => {
    expect(draw(buildFileTree(filesOf('a\u202Eb.py')))).toEqual(['a[U+202E]b.py']);
  });
});

describe('pickFile', () => {
  const files = filesOf('src/main.py', 'manifest.json', 'README.md');

  it('打开地址里指定的那个', () => {
    expect(pickFile(files, 'src/main.py')?.path).toBe('src/main.py');
  });

  it('地址里指定的这个版本里没有：不换成别的，地址里的行号是它的', () => {
    expect(pickFile(files, 'gone.py')).toBeUndefined();
    expect(pickFile(files, 'main.py')).toBeUndefined();
  });

  it('没指定时先看说明文件；技能包的在 skills/<技能名>/ 下面', () => {
    expect(pickFile(files, '')?.path).toBe('README.md');
    const skill = filesOf('README.md', 'manifest.json', 'skills/demo/SKILL.md');
    expect(pickFile(skill, '')?.path).toBe('skills/demo/SKILL.md');
  });

  it('同名的看路径最浅的；名字要整个一样', () => {
    const deep = filesOf('skills/demo/assets/SKILL.md', 'skills/demo/SKILL.md');
    expect(pickFile(deep, '')?.path).toBe('skills/demo/SKILL.md');
    expect(pickFile(filesOf('src/lib/README.md', 'README.md'), '')?.path).toBe('README.md');
    expect(pickFile(filesOf('a.py', 'NOT-README.md'), '')?.path).toBe('a.py');
  });

  it('一个说明文件都没有时用第一个，空包没有', () => {
    expect(pickFile(filesOf('x.py', 'y.py'), '')?.path).toBe('x.py');
    expect(pickFile([], '')).toBeUndefined();
  });
});
