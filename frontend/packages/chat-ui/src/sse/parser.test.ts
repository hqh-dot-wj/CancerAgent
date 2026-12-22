import { describe, expect, it } from 'vitest';
import { createSseParser } from './parser';
import type { SseEvent } from './stream';

const encoder = new TextEncoder();
const BOM = [0xef, 0xbb, 0xbf];

/** 把各块依次喂给一个新的解析器，返回派发的事件、retry 和最后的 id */
function parse(chunks: readonly Uint8Array[], lastEventId?: string) {
  const events: SseEvent[] = [];
  const retries: number[] = [];
  const parser = createSseParser(
    { onEvent: (event) => events.push(event), onReconnectTime: (ms) => retries.push(ms) },
    lastEventId,
  );
  for (const chunk of chunks) parser.push(chunk);
  return { events, retries, lastEventId: parser.lastEventId };
}

function parseText(text: string, lastEventId?: string) {
  return parse([encoder.encode(text)], lastEventId);
}

/** 在给定的字节位置切开 */
function cut(bytes: Uint8Array, at: readonly number[]): Uint8Array[] {
  const bounds = [0, ...at, bytes.length];
  return bounds.slice(1).map((end, index) => bytes.subarray(bounds[index] ?? 0, end));
}

/** 三种行尾混用，带多字节汉字、四字节的 emoji、注释和开头的 BOM */
const MIXED = [
  '\uFEFF: 心跳\r\n',
  'id: 1-0\r\n',
  'event: delta\r\n',
  'data: {"node_id":"answer","text":"你好，世界 🌏"}\r\n',
  '\r\n',
  'id: 2-0\r',
  'event: delta\r',
  'data: 第一行\r',
  'data: 第二行\r',
  '\r',
  'id: 3-0\n',
  'event: run.end\n',
  'data: {"status":"succeeded"}\n',
  '\n',
].join('');

const MIXED_EVENTS: SseEvent[] = [
  { id: '1-0', type: 'delta', data: '{"node_id":"answer","text":"你好，世界 🌏"}' },
  { id: '2-0', type: 'delta', data: '第一行\n第二行' },
  { id: '3-0', type: 'run.end', data: '{"status":"succeeded"}' },
];

describe('createSseParser', () => {
  it('dispatches id, event and data on a blank line; the type defaults to message', () => {
    const { events } = parseText('id: 1-0\nevent: run.start\ndata: {"a":1}\n\ndata: x\n\n');
    expect(events).toEqual([
      { id: '1-0', type: 'run.start', data: '{"a":1}' },
      { id: '1-0', type: 'message', data: 'x' },
    ]);
  });

  it('gives the same events however the bytes are split', () => {
    const bytes = encoder.encode(MIXED);
    const expected = JSON.stringify(MIXED_EVENTS);
    expect(parse([bytes]).events).toEqual(MIXED_EVENTS);
    // 一个字节一块
    expect(parse(cut(bytes, [...bytes.keys()].slice(1))).events).toEqual(MIXED_EVENTS);
    // 切成两块、三块的每一种切法；记下对不上的切点
    const wrong: string[] = [];
    for (let first = 1; first < bytes.length; first += 1) {
      for (let second = first; second < bytes.length; second += 1) {
        const at = second === first ? [first] : [first, second];
        if (JSON.stringify(parse(cut(bytes, at)).events) !== expected) wrong.push(at.join('/'));
      }
    }
    expect(wrong).toEqual([]);
  });

  it('counts a CR and an LF split across chunks as one line ending', () => {
    const chunks = ['data: a\r', '\ndata: b\r', '\n\r', '\n'].map((text) => encoder.encode(text));
    expect(parse(chunks).events).toEqual([{ id: '', type: 'message', data: 'a\nb' }]);
  });

  it('decodes a multi-byte character cut in the middle', () => {
    const bytes = encoder.encode('data: 你好\n\n');
    // 「你」是下标 6–8 的三个字节
    expect(parse(cut(bytes, [7])).events).toEqual([{ id: '', type: 'message', data: '你好' }]);
    expect(parse(cut(bytes, [7, 8])).events).toEqual([{ id: '', type: 'message', data: '你好' }]);
  });

  it('treats LF, CRLF and CR line endings alike', () => {
    const lines = ['id: 9', 'event: delta', 'data: 一', 'data: 二', '', ''];
    const expected = [{ id: '9', type: 'delta', data: '一\n二' }];
    for (const ending of ['\n', '\r\n', '\r']) {
      expect(parseText(lines.join(ending)).events).toEqual(expected);
    }
  });

  it('joins data lines with LF and keeps empty data lines', () => {
    const { events } = parseText('data: 第一行\ndata: 第二行\ndata\n\ndata:\n\n');
    expect(events.map((event) => event.data)).toEqual(['第一行\n第二行\n', '']);
  });

  it('strips exactly one space after the colon', () => {
    const { events } = parseText('data:x\n\ndata:  x\n\nevent:  t\ndata: y\n\n');
    expect(events).toEqual([
      { id: '', type: 'message', data: 'x' },
      { id: '', type: 'message', data: ' x' },
      { id: '', type: ' t', data: 'y' },
    ]);
  });

  it('ignores comments, unknown fields and blocks without data', () => {
    const { events } = parseText(': ping\n\n:\n\nfoo: bar\nDATA: no\n\nevent: only\n\ndata: x\n\n');
    // event 只对它所在的那条有效，空行后清掉
    expect(events).toEqual([{ id: '', type: 'message', data: 'x' }]);
  });

  it('keeps the last id, clears it on an empty id and ignores ids containing NUL', () => {
    const { events, lastEventId } = parseText(
      'id: 1\ndata: a\n\ndata: b\n\nid: 2\u0000x\ndata: c\n\nid\ndata: d\n\nid: 3\ndata: e\n\nid:\ndata: f\n\n',
    );
    expect(events.map((event) => [event.id, event.data])).toEqual([
      ['1', 'a'],
      ['1', 'b'],
      ['1', 'c'],
      ['', 'd'],
      ['3', 'e'],
      ['', 'f'],
    ]);
    expect(lastEventId).toBe('');
  });

  it('commits an id on a blank line even without data, and not before', () => {
    expect(parseText('id: 7\n\n').lastEventId).toBe('7');
    expect(parseText('id: 7\n\ndata: x\n\n').events).toEqual([
      { id: '7', type: 'message', data: 'x' },
    ]);
    expect(parseText('id: 8\ndata: x\n').lastEventId).toBe('');
  });

  it("continues from the previous connection's id", () => {
    const { events, lastEventId } = parseText('data: x\n\n', '5-0');
    expect(events).toEqual([{ id: '5-0', type: 'message', data: 'x' }]);
    expect(lastEventId).toBe('5-0');
  });

  it('accepts retry only when it is all ASCII digits', () => {
    const { retries, events } = parseText(
      'retry: 1500\nretry: 15s\nretry: -1\nretry: 1.5\nretry:\nretry:  20\nretry: ١٢\nretry: 0\n\n',
    );
    expect(retries).toEqual([1500, 0]);
    expect(events).toEqual([]);
  });

  it('strips one leading BOM, even when it is split, and only at the start', () => {
    const rest = encoder.encode('data: a\n\n\uFEFFdata: b\n\n');
    const bytes = new Uint8Array([...BOM, ...rest]);
    const expected = [{ id: '', type: 'message', data: 'a' }];
    expect(parse([bytes]).events).toEqual(expected);
    expect(parse(cut(bytes, [1, 2])).events).toEqual(expected);
  });

  it('keeps an unfinished line for the next chunk and holds an event until the blank line', () => {
    const events: SseEvent[] = [];
    const parser = createSseParser({ onEvent: (event) => events.push(event) });
    parser.push(encoder.encode('data: he'));
    parser.push(encoder.encode('llo\n'));
    expect(events).toEqual([]);
    parser.push(encoder.encode('\n'));
    expect(events).toEqual([{ id: '', type: 'message', data: 'hello' }]);
  });
});
