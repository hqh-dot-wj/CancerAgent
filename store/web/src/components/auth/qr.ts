import { create } from 'qrcode';

/** 二维码四周要留的空白，单位是格；少了有的手机扫不出来 */
export const QUIET_ZONE = 4;

export interface QrImage {
  /** 每边多少格，不含空白 */
  size: number;
  /** 全部黑色格子拼成的 SVG 路径，一格是 1×1 */
  path: string;
}

/** 在浏览器里生成二维码：内容里有两步验证的密钥，不能交给外部服务画 */
export function qrImage(text: string): QrImage {
  const { data, size } = create(text, { errorCorrectionLevel: 'M' }).modules;
  const cells = Array.from(data, (dark, index) =>
    dark ? `M${index % size} ${Math.floor(index / size)}h1v1h-1z` : '',
  );
  return { size, path: cells.join('') };
}
