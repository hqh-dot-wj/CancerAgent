.PHONY: help check check-backend check-executor check-store check-frontend gen-api gen-proto dev-infra-up dev-infra-down install-hooks

help:
	@echo "常用工程化命令："
	@echo "  make check           - 运行全量后端、执行服务、仓库、契约与前端检查"
	@echo "  make check-backend   - 运行 backend lint / format / mypy / import-linter / pytest"
	@echo "  make check-executor  - 运行 executor 全部检查"
	@echo "  make check-store     - 运行 store 前后端全部检查"
	@echo "  make check-frontend  - 运行 frontend Monorepo 全部检查与构建"
	@echo "  make gen-api         - 从 backend 导出 OpenAPI 并生成前端类型"
	@echo "  make gen-proto       - 编译 protos/ 契约至 backend 与 executor"
	@echo "  make dev-infra-up    - 启动本地 PG+pgvector / Redis / MinIO 依赖"
	@echo "  make dev-infra-down  - 停止本地基础依赖"
	@echo "  make install-hooks   - 安装 pre-commit 与 commit-msg Git 钩子"

check: check-backend check-executor check-store gen-api check-frontend

check-backend:
	uv run --directory backend ruff check .
	uv run --directory backend ruff format --check .
	uv run --directory backend mypy app worker scripts cli.py
	uv run --directory backend lint-imports
	uv run --directory backend pytest -m "unit or security or contract"

check-executor:
	uv run --directory executor ruff check .
	uv run --directory executor ruff format --check .
	uv run --directory executor mypy app runner
	uv run --directory executor pytest

check-store:
	uv run --directory store/backend ruff check .
	uv run --directory store/backend ruff format --check .
	uv run --directory store/backend mypy app
	uv run --directory store/backend pytest
	pnpm --dir store/web lint
	pnpm --dir store/web format:check
	pnpm --dir store/web typecheck
	pnpm --dir store/web build

gen-api:
	uv run --directory backend python scripts/export_openapi.py
	pnpm --dir frontend gen:api

gen-proto:
	uv run --directory backend python ../scripts/gen_proto.py

check-frontend:
	pnpm --dir frontend lint
	pnpm --dir frontend format:check
	pnpm --dir frontend typecheck
	pnpm --dir frontend test
	pnpm --dir frontend build

dev-infra-up:
	docker compose -f deploy/compose/docker-compose.dev.yml up -d

dev-infra-down:
	docker compose -f deploy/compose/docker-compose.dev.yml down

install-hooks:
	uvx pre-commit install --hook-type pre-commit --hook-type commit-msg
