/** 浅色、深色：默认跟随系统，系统切换时一起变；部署配置里也能固定成一种 */
export type ThemeMode = 'system' | 'light' | 'dark';

function paint(dark: boolean): void {
  // Element Plus 和 styles/theme.scss 都认 html.dark；color-scheme 管滚动条和原生控件
  document.documentElement.classList.toggle('dark', dark);
  document.documentElement.style.colorScheme = dark ? 'dark' : 'light';
}

export function applyTheme(mode: ThemeMode): void {
  if (mode !== 'system') {
    paint(mode === 'dark');
    return;
  }
  const query = window.matchMedia('(prefers-color-scheme: dark)');
  paint(query.matches);
  query.addEventListener('change', (event) => paint(event.matches));
}
