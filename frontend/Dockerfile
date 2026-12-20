# syntax=docker/dockerfile:1.7
# 企业智能体平台前端静态产物与 Nginx 托管镜像（admin-web + portal-web）
# 需在仓库根目录构建：docker build -f frontend/Dockerfile -t agent-platform-web .

FROM node:24-alpine AS builder

RUN corepack enable && corepack prepare pnpm@10.33.4 --activate

WORKDIR /workspace/frontend
COPY frontend/package.json frontend/pnpm-workspace.yaml frontend/pnpm-lock.yaml frontend/.npmrc ./
COPY frontend/apps/admin/package.json ./apps/admin/
COPY frontend/apps/portal/package.json ./apps/portal/
COPY frontend/packages/api-client/package.json ./packages/api-client/
COPY frontend/packages/chat-ui/package.json ./packages/chat-ui/
COPY frontend/packages/shared/package.json ./packages/shared/

RUN pnpm install --frozen-lockfile

COPY frontend ./
RUN pnpm build

FROM nginx:1.27-alpine AS runtime

COPY deploy/nginx/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /workspace/frontend/apps/admin/dist /usr/share/nginx/html/admin
COPY --from=builder /workspace/frontend/apps/portal/dist /usr/share/nginx/html/portal

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:80/ || exit 1
