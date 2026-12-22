## 变更说明

<!-- 简述本次 PR 解决的问题、关联的里程碑（M0-M6）或 ADR -->

## 架构与安全检查清单

- [ ] 模块边界符合 `docs/architecture.md` 第 7.1 节（`lint-imports` 通过，未跨模块直接访问表或 `repo`）
- [ ] 未硬编码密钥、Token 或真实内网地址；外部输入已校验
- [ ] 如变更后端 API，已同步更新 `docs/api/openapi.json` 及 `frontend/packages/api-client/src/generated/schema.d.ts`
- [ ] 已运行本地全量质检：`.\scripts\check.ps1 -Target all`（或 `make check`）
