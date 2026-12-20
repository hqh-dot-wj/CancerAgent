"""各命令的选项表，供 full_check_rules.py 区分「选项的值」和「位置参数（文件、目录）」。

只列会影响判断的：带值的选项（值不能当成文件参数），把运行缩小到部分测试的选项，
改变运行目录、运行范围的选项。纯数据，不含逻辑。
"""

from __future__ import annotations

PYTEST_VALUE_OPTIONS = frozenset(
    {
        "-m",
        "-k",
        "-p",
        "-n",
        "-c",
        "-o",
        "-W",
        "--maxfail",
        "--durations",
        "--rootdir",
        "--basetemp",
        "--confcutdir",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--cov-report",
        "--junitxml",
        "--log-level",
        "--log-cli-level",
        "--timeout",
        "--tb",
        "--import-mode",
        "--capture",
        "--color",
        "--dist",
    }
)
PYTEST_NARROWING = frozenset(
    {"-k", "--lf", "--last-failed", "--sw", "--stepwise", "--testmon", "--deselect"}
)
MARKER_OPTIONS = frozenset({"-m"})

VITEST_SUBCOMMANDS = frozenset(
    {"run", "related", "watch", "dev", "bench", "list", "typecheck", "init"}
)
VITEST_FULL_SUBCOMMANDS = frozenset({"run", "watch", "dev"})
VITEST_VALUE_OPTIONS = frozenset(
    {
        "--project",
        "-t",
        "--testNamePattern",
        "--reporter",
        "-c",
        "--config",
        "-r",
        "--root",
        "--dir",
        "--environment",
        "--pool",
        "--shard",
        "--bail",
        "--retry",
        "--maxWorkers",
        "--minWorkers",
        "--outputFile",
        "--mode",
        "--testTimeout",
    }
)
VITEST_NARROWING = frozenset({"-t", "--testNamePattern", "--changed"})

ESLINT_VALUE_OPTIONS = frozenset(
    {
        "--max-warnings",
        "-c",
        "--config",
        "--ext",
        "-f",
        "--format",
        "--rule",
        "--ignore-pattern",
        "--cache-location",
        "-o",
        "--output-file",
        "--parser",
        "--plugin",
    }
)

PNPM_VALUE_OPTIONS = frozenset(
    {"--dir", "-C", "--filter", "-F", "--reporter", "--loglevel", "--workspace-concurrency"}
)
PNPM_DIRS = frozenset({"--dir", "-C"})
PNPM_FILTERS = frozenset({"--filter", "-F"})
PNPM_RECURSIVE = frozenset({"-r", "--recursive"})
NPM_VALUE_OPTIONS = frozenset({"--prefix", "-w", "--workspace"})
NPM_PREFIX = frozenset({"--prefix"})
NPM_WORKSPACES = frozenset({"-w", "--workspace"})
NPX_VALUE_OPTIONS = frozenset({"-p", "--package", "--prefix"})

UV_VALUE_OPTIONS = frozenset(
    {
        "--directory",
        "--project",
        "--python",
        "-p",
        "--with",
        "--with-requirements",
        "--with-editable",
        "--env-file",
        "--package",
        "--group",
        "--extra",
        "--index",
        "--index-url",
        "--default-index",
        "-m",
        "--module",
    }
)
UV_DIRS = frozenset({"--directory", "--project"})
MAKE_VALUE_OPTIONS = frozenset({"-C", "-f", "--file", "-j", "--jobs", "-I", "-o", "-W"})
PYTHON_VALUE_OPTIONS = frozenset({"-X", "-W"})
