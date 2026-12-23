param(
  [ValidateSet('all', 'backend', 'executor', 'store', 'frontend', 'openapi')]
  [string]$Target = 'all'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

function Invoke-Step {
  param(
    [string]$Title,
    [scriptblock]$Action
  )
  Write-Host "`n==> $Title" -ForegroundColor Cyan
  & $Action
  if ($LASTEXITCODE -ne 0) {
    throw "步骤失败 ($LASTEXITCODE): $Title"
  }
}

Push-Location $Root
try {
  if ($Target -in @('all', 'backend')) {
    Invoke-Step 'backend: ruff check' { uv run --directory backend ruff check . }
    Invoke-Step 'backend: ruff format --check' { uv run --directory backend ruff format --check . }
    Invoke-Step 'backend: mypy' { uv run --directory backend mypy app worker scripts cli.py }
    Invoke-Step 'backend: import-linter' { uv run --directory backend lint-imports }
    Invoke-Step 'backend: pytest (unit + security + contract)' { uv run --directory backend pytest -m "unit or security or contract" }
  }

  if ($Target -in @('all', 'executor')) {
    Invoke-Step 'executor: ruff check' { uv run --directory executor ruff check . }
    Invoke-Step 'executor: ruff format --check' { uv run --directory executor ruff format --check . }
    Invoke-Step 'executor: mypy' { uv run --directory executor mypy app runner }
    Invoke-Step 'executor: pytest' { uv run --directory executor pytest }
  }

  if ($Target -in @('all', 'store')) {
    Invoke-Step 'store/backend: ruff check' { uv run --directory store/backend ruff check . }
    Invoke-Step 'store/backend: ruff format --check' { uv run --directory store/backend ruff format --check . }
    Invoke-Step 'store/backend: mypy' { uv run --directory store/backend mypy app scripts }
    Invoke-Step 'store/backend: pytest' { uv run --directory store/backend pytest }
    Invoke-Step 'store/web: lint (eslint + stylelint)' { pnpm --dir store/web lint }
    Invoke-Step 'store/web: format:check' { pnpm --dir store/web format:check }
    Invoke-Step 'store/web: typecheck' { pnpm --dir store/web typecheck }
    Invoke-Step 'store/web: test' { pnpm --dir store/web test }
    Invoke-Step 'store/web: build' { pnpm --dir store/web build }
  }

  if ($Target -in @('all', 'openapi')) {
    Invoke-Step 'openapi: export schema from backend' { uv run --directory backend python scripts/export_openapi.py }
    Invoke-Step 'openapi: generate frontend api-client types' { pnpm --dir frontend gen:api }
    Invoke-Step 'openapi: export schema from store/backend' { uv run --directory store/backend python -m scripts.export_openapi }
    Invoke-Step 'openapi: generate store/web types' { pnpm --dir store/web gen:api }
  }

  if ($Target -in @('all', 'frontend')) {
    Invoke-Step 'frontend: lint (eslint + stylelint)' { pnpm --dir frontend lint }
    Invoke-Step 'frontend: format:check' { pnpm --dir frontend format:check }
    Invoke-Step 'frontend: typecheck' { pnpm --dir frontend typecheck }
    Invoke-Step 'frontend: test' { pnpm --dir frontend test }
    Invoke-Step 'frontend: build' { pnpm --dir frontend build }
  }

  Write-Host "`nAll checks passed ($Target)." -ForegroundColor Green
} finally {
  Pop-Location
}
