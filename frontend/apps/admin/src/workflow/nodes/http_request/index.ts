import { Connection } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import { HTTP_TIMEOUT_DEFAULT_MS } from './httpRequest';
import HttpRequestCard from './HttpRequestCard.vue';
import HttpRequestPanel from './HttpRequestPanel.vue';

export { HTTP_TIMEOUT_DEFAULT_MS };

/**
 * HTTP 请求（agent-v1.md 第 3.3 节）：发一个请求，输出 status_code、headers、body、json；非 2xx 不算失败。
 * 后端是 app/agent/dsl/nodes/http_request.py；默认配置同共用样例 default-configs.json。
 * 地址的协议、主机、端口要写死，发布时按出网白名单检查（toolhub-v1.md 8.5）。
 */
export const httpRequestSpec = defineNodeSpec({
  type: 'http_request',
  milestone: 'M2.3',
  icon: Connection,
  idPrefix: 'http',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: () => ({
    method: 'GET',
    url: '',
    query: [],
    headers: [],
    body: { kind: 'none', content: '', form: [] },
    auth: { kind: 'none' },
    timeout_ms: HTTP_TIMEOUT_DEFAULT_MS,
  }),
  outlets: (config) => handlesOf('http_request', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('http_request', config, ctx.kind),
  card: HttpRequestCard,
  panel: HttpRequestPanel,
});

registerNode(httpRequestSpec);
