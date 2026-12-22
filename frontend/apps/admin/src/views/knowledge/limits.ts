/**
 * 知识库各弹窗的长度、条数上限，名字和后端常量相同（app/knowledge/schemas/、text/terms.py）。
 * src/api 下还没有对应常量的先放这里；改后端上限时一起改。
 */

/** 段落正文：schemas/paragraphs.py */
export const MAX_PARAGRAPH_CHARS = 16000;
/** 标题路径的层数与每层长度：schemas/paragraphs.py */
export const MAX_TITLE_DEPTH = 8;
export const MAX_TITLE_LENGTH = 200;
/** 一次添加的关联问题条数：schemas/paragraphs.py ParagraphQuestionsAddIn */
export const MAX_QUESTIONS_PER_BATCH = 20;

/** 问答导入：schemas/sources.py */
export const FAQ_ITEMS_MAX = 500;
export const SIMILAR_QUESTIONS_MAX = 15;
export const CATEGORY_MAX_LENGTH = 120;
export const URL_MAX_LENGTH = 2048;

/** 文档名与标签：schemas/documents.py */
export const FILENAME_MAX_LENGTH = 255;
export const DOCUMENT_TAG_MAX_LENGTH = 32;
export const DOCUMENT_TAGS_MAX = 20;

/** 单个术语、同义词的长度：text/terms.py */
export const MAX_TERM_CHARS = 64;
