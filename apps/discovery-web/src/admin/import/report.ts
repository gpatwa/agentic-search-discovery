// The "rejected rows" file.
import type { Rejection } from './validate';

/** Spreadsheets run cells that start like a formula; a leading quote keeps them as text. */
export const safeCell = (value: string): string => (/^[=+\-@\t\r]/.test(value) ? `'${value}` : value);

const quoted = (value: string) => `"${safeCell(value).replace(/"/g, '""')}"`;

export function rejectedCsv(rows: Rejection[]): string {
  const lines = [...rows].sort((a, b) => a.row - b.row).map((item) => [String(item.row), item.productId, item.reason].map(quoted).join(','));
  return ['row,product_id,reason', ...lines, ''].join('\r\n');
}

/** A download from a blob URL. It is a navigation, not a fetch, so the page's CSP does not apply to it. */
export function downloadCsv(name: string, text: string): void {
  const url = URL.createObjectURL(new Blob(['\ufeff', text], { type: 'text/csv;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
