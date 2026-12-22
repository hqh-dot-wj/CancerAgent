import { ref } from 'vue';
import { getDocumentDownload } from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';

/**
 * 下载原文件：先换一个预签名地址，再在当前页打开它。响应头 Content-Disposition 是 attachment，
 * 浏览器直接存文件、不离开页面；不开新窗口，免得异步之后被拦截弹窗。下载记审计（后端）。
 */
export async function downloadDocument(kbId: string, documentId: string): Promise<void> {
  const link = await getDocumentDownload(kbId, documentId);
  const anchor = document.createElement('a');
  anchor.href = link.url;
  anchor.download = link.filename;
  anchor.rel = 'noopener';
  anchor.click();
}

/** 按钮用：下载期间 downloading 为真，失败时弹出错误提示（如 409 文档正在上传、删除） */
export function useDocumentDownload() {
  const downloading = ref(false);

  async function download(kbId: string, documentId: string): Promise<void> {
    downloading.value = true;
    try {
      await downloadDocument(kbId, documentId);
    } catch (error) {
      showProblem(error);
    } finally {
      downloading.value = false;
    }
  }

  return { downloading, download };
}
