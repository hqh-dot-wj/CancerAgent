"""向量层：按空间分区的 kb_chunk_vector 的布局、DDL、字面量、写入、缺失查询、删除。"""

from app.knowledge.vectors.layout import (
    SpaceLayout,
    cosine_distance,
    ensure_space_partition,
    partition_name,
    query_cast,
    vector_expr,
)
from app.knowledge.vectors.literals import vector_literal
from app.knowledge.vectors.writer import (
    ChunkToEmbed,
    delete_space_vectors,
    missing_chunks,
    set_document_vectors_enabled,
    set_paragraph_vectors_enabled,
    write_vectors,
)

__all__ = [
    "ChunkToEmbed",
    "SpaceLayout",
    "cosine_distance",
    "delete_space_vectors",
    "ensure_space_partition",
    "missing_chunks",
    "partition_name",
    "query_cast",
    "set_document_vectors_enabled",
    "set_paragraph_vectors_enabled",
    "vector_expr",
    "vector_literal",
    "write_vectors",
]
