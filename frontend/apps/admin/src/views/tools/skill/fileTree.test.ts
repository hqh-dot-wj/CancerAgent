import { describe, expect, it } from 'vitest';
import type { SkillFileOut } from '@/api/packages';
import { type FileNode, fileTree } from './fileTree';

function file(path: string): SkillFileOut {
  return { path, size: 1, is_text: true };
}

/** 缩进表示层级，目录后面带 / */
function outline(nodes: readonly FileNode[], indent = ''): string[] {
  return nodes.flatMap((node) => [
    `${indent}${node.name}${node.file ? '' : '/'}`,
    ...outline(node.children, `${indent}  `),
  ]);
}

describe('fileTree', () => {
  it('nests files by path, folders first, then by name', () => {
    const paths = ['SKILL.md', 'scripts/b.py', 'assets/a/x.png', 'scripts/a.py', 'README.md'];
    expect(outline(fileTree(paths.map(file)))).toEqual([
      'assets/',
      '  a/',
      '    x.png',
      'scripts/',
      '  a.py',
      '  b.py',
      'README.md',
      'SKILL.md',
    ]);
  });

  it('keeps full paths as keys and has nothing for no files', () => {
    const [folder] = fileTree([file('scripts/a.py')]);
    expect(folder?.path).toBe('scripts');
    expect(folder?.children[0]?.path).toBe('scripts/a.py');
    expect(fileTree([])).toEqual([]);
  });
});
