import type { FileEntry } from '@/api/types';
import { revealInvisible } from '@/utils/invisible';

export interface FileNode {
  /** 树节点的标识：文件是路径，目录是带结尾斜杠的路径 */
  key: string;
  label: string;
  /** 目录没有 */
  file?: FileEntry;
  children?: FileNode[];
}

/** 打开文件页签时先看的，按这个顺序找 */
const ENTRY_FILES = ['SKILL.md', 'README.md', 'manifest.json'] as const;

function compareNodes(left: FileNode, right: FileNode): number {
  const folders = Number(right.children !== undefined) - Number(left.children !== undefined);
  return folders || left.label.localeCompare(right.label, 'en');
}

function folderOf(parent: FileNode, name: string): FileNode {
  const key = `${parent.key}${name}/`;
  const children = (parent.children ??= []);
  let folder = children.find((node) => node.key === key);
  if (!folder) {
    folder = { key, label: revealInvisible(name), children: [] };
    children.push(folder);
  }
  return folder;
}

function sortTree(nodes: FileNode[]): FileNode[] {
  nodes.forEach((node) => node.children && sortTree(node.children));
  return nodes.sort(compareNodes);
}

/** 扁平的路径列表 → 目录树，目录在前，同级按名称排 */
export function buildFileTree(files: readonly FileEntry[]): FileNode[] {
  const root: FileNode = { key: '', label: '', children: [] };
  for (const file of files) {
    const names = file.path.split('/');
    const label = revealInvisible(names.pop() ?? '');
    const parent = names.reduce(folderOf, root);
    parent.children?.push({ key: file.path, label, file });
  }
  return sortTree(root.children ?? []);
}

/** 叫这个名字的文件，在哪个目录都行；有好几个时取路径最浅的 */
function shallowest(files: readonly FileEntry[], name: string): FileEntry | undefined {
  return files
    .map((file) => ({ file, names: file.path.split('/') }))
    .filter(({ names }) => names.at(-1) === name)
    .sort((left, right) => left.names.length - right.names.length)[0]?.file;
}

/**
 * 打开哪个文件。地址里指定了就只认它，这个版本里没有时是 undefined：换成别的文件，
 * 地址里的行号就对不上了。没指定时挑一个说明文件；技能包的在 skills/<技能名>/ 下面。
 */
export function pickFile(files: readonly FileEntry[], path: string): FileEntry | undefined {
  if (path) {
    return files.find((file) => file.path === path);
  }
  for (const name of ENTRY_FILES) {
    const found = shallowest(files, name);
    if (found) {
      return found;
    }
  }
  return files[0];
}
