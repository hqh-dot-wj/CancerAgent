import type { SkillFileOut } from '@/api/packages';

/** 技能目录里的一项：目录，或者一个文件 */
export interface FileNode {
  /** 相对技能目录的路径，同时当树节点的 key */
  readonly path: string;
  readonly name: string;
  /** 目录为 null */
  readonly file: SkillFileOut | null;
  readonly children: FileNode[];
}

/** 目录在前，同类按名字排 */
function byKindAndName(left: FileNode, right: FileNode): number {
  const kind = Number(left.file !== null) - Number(right.file !== null);
  return kind || left.name.localeCompare(right.name);
}

function sorted(nodes: readonly FileNode[]): FileNode[] {
  return [...nodes]
    .sort(byKindAndName)
    .map((node) => ({ ...node, children: sorted(node.children) }));
}

/** 接口给的是平铺的文件列表，按路径拼成树（store-v1.md 12.2） */
export function fileTree(files: readonly SkillFileOut[]): FileNode[] {
  const roots: FileNode[] = [];
  const folders = new Map<string, FileNode[]>([['', roots]]);

  /** 某个目录的子节点；上级目录还没有时先建出来 */
  function childrenOf(folder: string): FileNode[] {
    const known = folders.get(folder);
    if (known) {
      return known;
    }
    const node: FileNode = { path: folder, name: nameOf(folder), file: null, children: [] };
    childrenOf(parentOf(folder)).push(node);
    folders.set(folder, node.children);
    return node.children;
  }

  for (const file of files) {
    const { path } = file;
    childrenOf(parentOf(path)).push({ path, name: nameOf(path), file, children: [] });
  }
  return sorted(roots);
}

function parentOf(path: string): string {
  return path.slice(0, Math.max(path.lastIndexOf('/'), 0));
}

function nameOf(path: string): string {
  return path.slice(path.lastIndexOf('/') + 1);
}
