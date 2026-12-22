import type { SseEvent } from './stream';

/**
 * SSE 的增量解析器，按 WHATWG HTML「Interpreting an event stream」（admin-agent-v1.md 第 5.2 节）：
 * - 字节用 TextDecoder 流式解码：多字节字符被切在两块里也对，开头的一个 BOM 由它去掉；
 * - 行尾认 CRLF、LF、CR，CR 和 LF 拆在两块里也只算一个行尾；不完整的行留到下一块；
 * - 流在事件中途结束时，没遇到空行的那条不派发：每个连接用一个新的解析器，丢掉旧的即可。
 */

const LINE_BREAK = /\r\n|\r|\n/;
const DIGITS_ONLY = /^\d+$/;
const NUL = '\u0000';
const DEFAULT_EVENT_TYPE = 'message';

export interface SseParserHandlers {
  onEvent(event: SseEvent): void;
  /** retry 字段：服务端给的重连间隔（毫秒），只认纯数字 */
  onReconnectTime?(ms: number): void;
}

export interface SseParser {
  /** 喂一块字节 */
  push(chunk: Uint8Array): void;
  /** 最近一次派发（遇到空行）时的 id，重连时带上；空串表示没有 */
  readonly lastEventId: string;
}

class Parser implements SseParser {
  private readonly decoder = new TextDecoder();
  private readonly handlers: SseParserHandlers;
  /** 还没遇到行尾的半行 */
  private pending = '';
  /** 上一块以 CR 结尾：这一块开头的 LF 和它是同一个行尾 */
  private afterCr = false;
  private data = '';
  private type = '';
  private idBuffer: string;
  private committedId: string;

  constructor(handlers: SseParserHandlers, lastEventId: string) {
    this.handlers = handlers;
    this.idBuffer = lastEventId;
    this.committedId = lastEventId;
  }

  get lastEventId(): string {
    return this.committedId;
  }

  push(chunk: Uint8Array): void {
    const text = this.skipLf(this.decoder.decode(chunk, { stream: true }));
    const lines = text.split(LINE_BREAK);
    if (lines.length === 1) {
      this.pending += text;
      return;
    }
    this.afterCr = text.endsWith('\r');
    const head = this.pending;
    this.pending = lines.pop() ?? '';
    lines.forEach((line, index) => this.processLine(index === 0 ? head + line : line));
  }

  /** 解码器可能因为字符没收全返回空串，这时 CR 后面是什么还不知道 */
  private skipLf(text: string): string {
    if (!this.afterCr || text === '') return text;
    this.afterCr = false;
    return text.startsWith('\n') ? text.slice(1) : text;
  }

  private processLine(line: string): void {
    if (line === '') {
      this.dispatch();
      return;
    }
    // 冒号开头的是注释，比如心跳 : ping
    if (line.startsWith(':')) return;
    const colon = line.indexOf(':');
    if (colon === -1) {
      this.applyField(line, '');
      return;
    }
    const value = line.slice(colon + 1);
    this.applyField(line.slice(0, colon), value.startsWith(' ') ? value.slice(1) : value);
  }

  private applyField(field: string, value: string): void {
    switch (field) {
      case 'data':
        this.data += `${value}\n`;
        break;
      case 'event':
        this.type = value;
        break;
      case 'id':
        // 空值清空上一个 id；含 NUL 的整个忽略
        if (!value.includes(NUL)) this.idBuffer = value;
        break;
      case 'retry':
        if (DIGITS_ONLY.test(value)) this.handlers.onReconnectTime?.(Number(value));
        break;
      default:
        break;
    }
  }

  /** 空行：id 无论有没有 data 都生效；没有 data 时不派发 */
  private dispatch(): void {
    this.committedId = this.idBuffer;
    const { data, type } = this;
    this.data = '';
    this.type = '';
    if (data === '') return;
    this.handlers.onEvent({
      id: this.committedId,
      type: type || DEFAULT_EVENT_TYPE,
      data: data.slice(0, -1),
    });
  }
}

/**
 * lastEventId 是上一个连接最后的 id：新连接的事件不带 id 字段时沿用它（和浏览器的 EventSource 一致）。
 */
export function createSseParser(handlers: SseParserHandlers, lastEventId = ''): SseParser {
  return new Parser(handlers, lastEventId);
}
