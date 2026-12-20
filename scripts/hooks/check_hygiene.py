"""跨平台轻量仓库卫生校验钩子（防合并冲突、防大文件、防私密密钥泄露、JSON/TOML 语法）。"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import tomllib

MAX_FILE_BYTES = 1024 * 1024  # 1 MiB
CONFLICT_RE = re.compile(rb"^(<{7} |={7}$|>{7} )", re.MULTILINE)
SECRET_PATTERNS = [
    ("Private Key", re.compile(rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")),
    ("OpenAI/API Token", re.compile(rb"\bsk-[A-Za-z0-9_-]{24,}\b")),
    ("AWS Access Key", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
]
IGNORED_PREFIXES = ("video/", "backups/", "out/", "reference/")


def should_skip(rel_posix: str) -> bool:
    return rel_posix.startswith(IGNORED_PREFIXES) or rel_posix == "antigravity-particles.html"


def check_file(path: pathlib.Path, root: pathlib.Path) -> list[str]:
    errors: list[str] = []
    if not path.is_file():
        return errors

    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = path.as_posix()

    if should_skip(rel):
        return errors

    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        errors.append(f"[大文件] {rel} ({size // 1024} KiB > 1024 KiB)")
        return errors

    raw = path.read_bytes()
    if b"\x00" in raw:
        return errors

    if CONFLICT_RE.search(raw):
        errors.append(f"[合并冲突标记] {rel}")

    if not rel.endswith(".env.example") and rel != "scripts/hooks/check_hygiene.py":
        for label, regex in SECRET_PATTERNS:
            if regex.search(raw):
                errors.append(f"[疑似密钥泄露: {label}] {rel}")

    if path.suffix == ".json":
        try:
            json.loads(raw.decode("utf-8"))
        except Exception as exc:
            errors.append(f"[JSON 语法错误] {rel}: {exc}")
    elif path.suffix == ".toml":
        try:
            tomllib.loads(raw.decode("utf-8"))
        except Exception as exc:
            errors.append(f"[TOML 语法错误] {rel}: {exc}")

    return errors


def main(argv: list[str]) -> int:
    root = pathlib.Path.cwd()
    all_errors: list[str] = []
    for arg in argv[1:]:
        all_errors.extend(check_file(pathlib.Path(arg), root))

    if all_errors:
        for err in all_errors:
            print(err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
