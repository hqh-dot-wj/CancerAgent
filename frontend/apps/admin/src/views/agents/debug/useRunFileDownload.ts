import { ElMessage } from 'element-plus';
import { reactive } from 'vue';
import { useI18n } from 'vue-i18n';
import { getRunFile, type RunFileLinkOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import { isHttpUrl, type RunFile } from './runFiles';

/** 在当前页打开：响应头让浏览器直接存文件、不离开页面；不开新窗口，免得异步之后被拦截弹窗 */
function openLink(link: RunFileLinkOut): void {
  const anchor = document.createElement('a');
  anchor.href = link.url;
  anchor.download = link.filename;
  anchor.rel = 'noopener noreferrer';
  anchor.click();
}

/**
 * 下载产出的文件（store-v1.md 10.5）：先换一个预签名地址再打开，做法同知识库的文档下载。
 * runId 是正在看的那次运行。文件不存在、已过期时弹出说明。
 */
export function useRunFileDownload(runId: () => string) {
  const { t } = useI18n();
  /** 正在换地址的文件，可以同时有几个 */
  const downloading = reactive(new Set<string>());

  async function download(file: RunFile): Promise<void> {
    downloading.add(file.id);
    try {
      const link = await getRunFile(runId(), file.id);
      if (isHttpUrl(link.url)) {
        openLink(link);
      } else {
        ElMessage.error(t('agentRuns.files.invalidLink'));
      }
    } catch (error) {
      showProblem(error);
    } finally {
      downloading.delete(file.id);
    }
  }

  return { downloading, download };
}
