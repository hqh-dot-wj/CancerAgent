-- 本地开发数据库初始化：启用 pgvector 扩展（对应 docs/architecture.md 第 8.3 & 15 章）
CREATE EXTENSION IF NOT EXISTS vector;
