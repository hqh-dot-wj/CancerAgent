@AGENTS.md

## Claude Code

上面导入的是各代理共用的约定，下面只针对 Claude Code。

### 钩子

`.claude/settings.json` 配了下面几个钩子。被拦下时按提示改代码或改命令，不要换工具、脚本或子代理绕过去。

- 改文件后（Edit、Write）：`scripts/hooks/agent_guard.py post-edit`，只查刚改的那个文件。`.py` 查代码形状，`frontend/`、`store/web/` 下的 `.ts`、`.vue`、`.js` 等跑 ESLint。
  - 用 Bash 或 Python 脚本改的文件不经过这个钩子，改完自己补跑：`uv run --python 3.13 python scripts/hooks/check_code_shape.py --agent <文件>`，前端跑 `pnpm exec eslint <文件>`。
  - 样式文件钩子不查，改完自己跑 `pnpm exec stylelint <文件>`。
- 跑命令前（Bash、PowerShell）：
  - `agent_guard.py pre-shell`：拦下改受保护文件、带 `--no-verify`、重建基线的命令。
  - `full_check_guard.py pre-shell`：拦下不必要的全量检查，并列出该跑的相关测试。拦的是两种情况：
    - 12 小时内跑过同一项全量，之后这一侧没有文件改动；
    - 30 分钟内跑过，之后只改了不超过 5 个文件，而且没动配置和锁文件（conftest、pyproject、package.json、锁文件、tsconfig、vite 或 vitest 配置、eslint 配置、项目根目录下的文件）。
  - 收尾时确实要跑全量，在命令里加 `AGENT_FULL_CHECK=1`。

### 受保护文件

AGENTS.md 列出的受保护文件在 `permissions.deny` 里禁止 Edit。被拒后说明原因交给用户，不要换 Bash、脚本或子代理去改。

### 子代理

- 派活时写明：只跑自己改动相关的测试和检查，不跑全量。
- 报告里要列出跑过的测试文件，以及每项检查各跑了几次。

### Windows

- 查 CRLF 要用 `grep -U`：Windows 上的 grep 默认会先去掉行尾的 CR，不加 `-U` 查不出来。
