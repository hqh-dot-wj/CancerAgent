"""Conventional Commits 提交信息校验钩子（对齐成熟项目 commitlint 规则）。

检查规则：
- 允许类型：feat | fix | perf | style | docs | test | refactor | build | ci |
  chore | revert | wip | types | release
- 标题长度不超过 108 字符
- 如存在正文，标题与正文之间需空一行
"""

from __future__ import annotations

import pathlib
import re
import sys

MAX_HEADER_LENGTH = 108
PATTERN = re.compile(
    r"^(feat|fix|perf|style|docs|test|refactor|build|ci|chore|revert|wip|types|release)"
    r"(\([a-z0-9][a-z0-9._/-]*\))?!?:\s+.+$"
)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("用法: check_commit_msg.py <commit-msg-file>", file=sys.stderr)
        return 1

    msg_path = pathlib.Path(argv[1])
    raw_lines = [
        line.rstrip()
        for line in msg_path.read_text(encoding="utf-8-sig").splitlines()
        if not line.lstrip().startswith("#")
    ]
    non_empty = [line for line in raw_lines if line.strip()]
    if not non_empty:
        print("提交信息不能为空。", file=sys.stderr)
        return 1

    subject = non_empty[0].strip()
    if subject.startswith(("Merge ", "Revert ")) or "init" in subject.lower():
        return 0

    if len(subject) > MAX_HEADER_LENGTH:
        print(
            f"提交标题超过最大长度 {MAX_HEADER_LENGTH}（当前 {len(subject)}）：{subject}",
            file=sys.stderr,
        )
        return 1

    if not PATTERN.match(subject):
        print(
            "提交信息不符合 Conventional Commits 规范。\n"
            "示例: feat(admin): add i18n language switcher\n"
            "允许类型: feat|fix|perf|style|docs|test|refactor|build|ci|"
            "chore|revert|wip|types|release\n"
            f"当前标题: {subject}",
            file=sys.stderr,
        )
        return 1

    first_idx = raw_lines.index(non_empty[0])
    if first_idx + 1 < len(raw_lines) and raw_lines[first_idx + 1].strip():
        print("提交标题与正文之间必须保留一个空行。", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
