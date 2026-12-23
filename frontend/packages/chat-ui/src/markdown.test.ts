import MarkdownIt, { type Token } from 'markdown-it';
import { afterEach, describe, expect, it } from 'vitest';
import { createApp, Fragment, h, nextTick, ref, render, type VNode } from 'vue';
import { MarkdownContent, renderMarkdownVNodes, renderTokens } from './markdown';

const hosts: HTMLElement[] = [];

/** 挂进一个不在文档里的元素，再按 DOM 断言 */
function mountNodes(nodes: VNode[]): HTMLElement {
  const host = document.createElement('div');
  render(h(Fragment, nodes), host);
  hosts.push(host);
  return host;
}

function show(markdown: string): HTMLElement {
  return mountNodes(renderMarkdownVNodes(markdown));
}

function showDocument(markdown: string): HTMLElement {
  return mountNodes(renderMarkdownVNodes(markdown, 'document'));
}

/** 整棵树里出现过的属性，写成 tag[name] */
function attributesIn(host: HTMLElement): string[] {
  return [...host.querySelectorAll('*')].flatMap((node) =>
    node.getAttributeNames().map((name) => `${node.tagName.toLowerCase()}[${name}]`),
  );
}

/** markdown-it 默认配置解析，再逐个改 token，模拟带了别的属性的 token 流 */
function tokensOf(markdown: string, change: (token: Token) => void): Token[] {
  const tokens = new MarkdownIt().parse(markdown, {});
  for (const token of tokens.flatMap((block) => [block, ...(block.children ?? [])])) {
    change(token);
  }
  return tokens;
}

const SAMPLE =
  '# 标题\n\n3. 项\n\n| 列 |\n| :-- |\n| 值 |\n\n[链接](https://example.com)\n\n```js\nx\n```';

afterEach(() => {
  for (const host of hosts.splice(0)) {
    render(null, host);
  }
});

describe('renderMarkdownVNodes', () => {
  it('renders block and inline Markdown as elements', () => {
    const host = show(
      '# 标题\n\n**粗体**、*斜体*、~~删除~~ 和 `代码`\n\n- 一\n- 二\n\n3. 三\n4. 四\n\n> 引用\n\n---\n\n| 列 |\n| --- |\n| 值 |',
    );
    expect(host.innerHTML).toBe(
      '<h1>标题</h1>' +
        '<p><strong>粗体</strong>、<em>斜体</em>、<s>删除</s> 和 <code>代码</code></p>' +
        '<ul><li>一</li><li>二</li></ul>' +
        '<ol start="3"><li>三</li><li>四</li></ol>' +
        '<blockquote><p>引用</p></blockquote>' +
        '<hr>' +
        '<table><thead><tr><th>列</th></tr></thead><tbody><tr><td>值</td></tr></tbody></table>',
    );
  });

  it('keeps paragraphs only in loose lists', () => {
    expect(show('- 一\n\n- 二').innerHTML).toBe('<ul><li><p>一</p></li><li><p>二</p></li></ul>');
  });

  it('shows raw HTML as text instead of letting it take effect', () => {
    const host = show(
      '<script>alert(1)</script>\n\n<img src=x onerror="alert(2)">\n\n段落里 <a href="javascript:alert(3)">点我</a> <b>粗</b>',
    );
    expect(host.querySelector('script, img, a, b')).toBeNull();
    expect(attributesIn(host)).toEqual([]);
    expect(host.textContent).toContain('<script>alert(1)</script>');
    expect(host.textContent).toContain('<img src=x onerror="alert(2)">');
    expect(host.textContent).toContain('<a href="javascript:alert(3)">点我</a> <b>粗</b>');
  });

  it.each([
    '[点我](javascript:alert(1))',
    '[点我](JavaScript:alert(1))',
    '[点我](javascript&#58;alert(1))',
    '[点我](  javascript:alert(1))',
    '<javascript:alert(1)>',
    '[点我][x]\n\n[x]: javascript:alert(1)',
    '[点我](vbscript:msgbox(1))',
    '[点我](file:///etc/passwd)',
    '[点我](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)',
    '[点我](data:image/png;base64,iVBORw0KGgo=)',
    '[点我](tel:10086)',
  ])('does not make %j a link, and keeps its text', (source) => {
    const host = show(source);
    expect(host.querySelector('a')).toBeNull();
    expect(host.textContent).not.toBe('');
  });

  it('keeps http, https, mailto and relative links, with only href and rel', () => {
    const host = show(
      '[文档](https://example.com/a?b=1 "说明") <http://example.com> [邮件](mailto:a@example.com) [相对](/docs#x)\n\n见 https://example.com/x 。report.py 和 example.com 不是链接',
    );
    const links = [...host.querySelectorAll('a')];
    expect(links.map((link) => link.getAttribute('href'))).toEqual([
      'https://example.com/a?b=1',
      'http://example.com',
      'mailto:a@example.com',
      '/docs#x',
      'https://example.com/x',
    ]);
    expect(links.every((link) => link.rel === 'noopener noreferrer')).toBe(true);
    expect(new Set(attributesIn(host))).toEqual(new Set(['a[href]', 'a[rel]']));
  });

  it('never creates an img: an image becomes a link that fetches nothing until clicked', () => {
    const host = show('![a](https://evil/x.png)\n\n![b][r]\n\n[r]: https://evil/y.png');
    expect(host.querySelector('img')).toBeNull();
    const links = [...host.querySelectorAll('a')];
    expect(links.map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['a', 'https://evil/x.png'],
      ['b', 'https://evil/y.png'],
    ]);
  });

  it('turns single newlines into br and keeps code as text', () => {
    const host = show('第一行\n第二行  \n第三行\n\n```\n<b>x</b>\n```\n\n    <i>缩进</i>');
    expect(host.querySelectorAll('p > br')).toHaveLength(2);
    const blocks = [...host.querySelectorAll('pre > code')].map((code) => code.textContent);
    expect(blocks).toEqual(['<b>x</b>\n', '<i>缩进</i>\n']);
    expect(host.querySelector('b, i')).toBeNull();
  });

  it('keeps a plain code language as a class and drops anything else', () => {
    const host = show(
      '```js"><script>alert(1)</script>\nx\n```\n\n```c++ 其余忽略\ny\n```\n\n```\nz\n```',
    );
    const classes = [...host.querySelectorAll('pre > code')].map((code) => code.className);
    expect(classes).toEqual(['', 'language-c++', '']);
    expect(host.querySelector('script')).toBeNull();
  });

  it('lets only table alignment through as style', () => {
    const host = show('| 左 | 中 | 右 | 无 |\n| :-- | :-: | --: | --- |\n| 1 | 2 | 3 | 4 |');
    const styled = [...host.querySelectorAll<HTMLElement>('[style]')];
    expect(styled.map((cell) => `${cell.textContent} ${cell.style.cssText}`)).toEqual([
      '左 text-align: left;',
      '中 text-align: center;',
      '右 text-align: right;',
      '1 text-align: left;',
      '2 text-align: center;',
      '3 text-align: right;',
    ]);
  });
});

describe('renderMarkdownVNodes for documents', () => {
  it('opens absolute links in a new window and keeps relative ones as text', () => {
    const host = showDocument(
      '[官网](https://example.com) [邮件](mailto:a@example.com) [许可证](./LICENSE) [用法](#usage) [主机](//example.com/x)\n\n见 https://example.com/x',
    );
    const links = [...host.querySelectorAll('a')];
    expect(links.map((link) => link.getAttribute('href'))).toEqual([
      'https://example.com',
      'mailto:a@example.com',
      'https://example.com/x',
    ]);
    expect(links.every((link) => link.target === '_blank')).toBe(true);
    expect(links.every((link) => link.rel === 'noopener noreferrer')).toBe(true);
    expect(host.textContent).toContain('许可证 用法 主机');
  });

  it('shows only the alternative text of images, inside links too', () => {
    const host = showDocument(
      '![架构 **图**](https://evil.test/x.png "标题") [![状态](https://evil.test/b.svg)](https://example.com) ![](https://evil.test/c.png)',
    );
    expect(host.querySelector('img')).toBeNull();
    expect(host.innerHTML).not.toContain('evil.test');
    expect(host.innerHTML).toBe(
      '<p>架构 图 <a href="https://example.com" rel="noopener noreferrer" target="_blank">状态</a> </p>',
    );
  });

  it('joins lines broken only by a newline, and still breaks on two spaces', () => {
    const host = showDocument('第一行\n第二行  \n第三行');
    expect(host.querySelectorAll('br')).toHaveLength(1);
    expect(host.querySelector('p')?.textContent).toBe('第一行\n第二行第三行');
  });

  it.each(['[点我](javascript:alert(1))', '[点我](data:text/html;base64,eA==)', '<b>粗</b>'])(
    'keeps %j as text',
    (source) => {
      const host = showDocument(source);
      expect(host.querySelector('a, b')).toBeNull();
      expect(host.textContent).not.toBe('');
    },
  );
});

describe('renderTokens', () => {
  it('ignores attributes outside the whitelist', () => {
    const tokens = tokensOf(SAMPLE, (token) => {
      token.attrSet('onclick', 'alert(1)');
      token.attrSet('class', 'x');
      token.attrSet('target', '_blank');
      token.attrSet('title', 't');
    });
    expect(new Set(attributesIn(mountNodes(renderTokens(tokens))))).toEqual(
      new Set(['ol[start]', 'th[style]', 'td[style]', 'a[href]', 'a[rel]', 'code[class]']),
    );
  });

  it('drops whitelisted attributes whose values are not the expected shape', () => {
    const tokens = tokensOf(SAMPLE, (token) => {
      if (token.type === 'heading_open') token.tag = 'script';
      if (token.type === 'ordered_list_open') token.attrSet('start', '3" onclick="alert(1)');
      if (token.type === 'th_open') token.attrSet('style', 'color:red');
      if (token.type === 'td_open') token.attrSet('style', 'text-align:left;background:url(x)');
      if (token.type === 'fence') token.info = 'js"><script>';
    });
    const host = mountNodes(renderTokens(tokens));
    expect(attributesIn(host)).toEqual(['a[href]', 'a[rel]']);
    expect(host.querySelector('script')).toBeNull();
    expect(host.textContent).toContain('标题');
  });

  it.each([' javascript:alert(1)', 'java\tscript:alert(1)', 'JAVASCRIPT:alert(1)', 'about:blank'])(
    'keeps the text of a link to %j but not the link',
    (href) => {
      const tokens = tokensOf('[链接](https://example.com)', (token) => {
        if (token.type === 'link_open') token.attrSet('href', href);
      });
      expect(mountNodes(renderTokens(tokens)).innerHTML).toBe('<p>链接</p>');
    },
  );

  it('prints unknown tokens as text instead of dropping them', () => {
    const tokens = new MarkdownIt({ html: true }).parse(
      '<div onclick="x">块</div>\n\n段 <b>粗</b>',
      {},
    );
    const open = new MarkdownIt.Token('custom_open', 'marquee', 1);
    open.attrSet('onclick', 'alert(1)');
    const leaf = new MarkdownIt.Token('custom_leaf', 'marquee', 0);
    leaf.content = '自定义';
    tokens.push(open, leaf, new MarkdownIt.Token('custom_close', 'marquee', -1));
    const host = mountNodes(renderTokens(tokens));
    expect(host.querySelector('div, b, marquee')).toBeNull();
    expect(attributesIn(host)).toEqual([]);
    expect(host.textContent).toContain('<div onclick="x">块</div>');
    expect(host.textContent).toContain('段 <b>粗</b>');
    expect(host.textContent).toContain('自定义');
  });

  it('ignores a stray closing token and closes what is left open', () => {
    const tokens = new MarkdownIt().parse('**粗**', {}).slice(0, -1);
    const stray = new MarkdownIt.Token('paragraph_close', 'p', -1);
    expect(mountNodes(renderTokens([stray, ...tokens])).innerHTML).toBe(
      '<p><strong>粗</strong></p>',
    );
  });
});

describe('MarkdownContent', () => {
  it('renders into one div that takes the class, and follows the text', async () => {
    const text = ref('**一**');
    const host = document.createElement('div');
    const app = createApp({
      render: () => h(MarkdownContent, { class: 'answer', text: text.value }),
    });
    app.mount(host);
    expect(host.innerHTML).toBe('<div class="answer"><p><strong>一</strong></p></div>');

    text.value = '*二*\n\n<b>三</b>';
    await nextTick();
    expect(host.innerHTML).toBe(
      '<div class="answer"><p><em>二</em></p><p>&lt;b&gt;三&lt;/b&gt;</p></div>',
    );
    app.unmount();
  });

  it('takes the document variant as a prop', () => {
    const host = mountNodes([
      h(MarkdownContent, { text: '![图](https://evil.test/x.png)', variant: 'document' }),
    ]);
    expect(host.innerHTML).toBe('<div><p>图</p></div>');
  });
});
