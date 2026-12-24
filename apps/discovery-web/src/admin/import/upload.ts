// Sends products in sequential batches, waiting and retrying when the API is busy.
import { AdminApiError, errorMessage, NETWORK_STATUS } from '../api/errors';
import type { LoadResponse } from '../api/types';
import { BODY_OVERHEAD, MAX_BODY_BYTES, type Product, type Rejection, type UploadItem } from './validate';

export const FIRST_BATCH = 50;
export const KEYWORD_BATCH = 500; // without embedding, writes are quick
export const MAX_RETRIES = 5;
const MAX_WAIT_SECONDS = 120;
export const INDEX_REFUSED = 'the index refused this product, usually because an attribute already has another type';

export type Progress = { total: number; imported: number; rejected: number; waitingSeconds: number | null };
export type StopKind = 'cancelled' | 'quota' | 'signed_out' | 'error';
export type Outcome = {
  imported: number;
  rejected: Rejection[];
  notSent: UploadItem[];
  stop: { kind: StopKind; message: string } | null;
};

export type UploadOptions = {
  send(products: Product[]): Promise<LoadResponse>;
  /** Aborting lets the request in flight finish and sends nothing more. */
  signal?: AbortSignal;
  onProgress?(progress: Progress): void;
  sleep?(ms: number, signal?: AbortSignal): Promise<void>;
};

export function abortableSleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) { resolve(); return; }
    const done = () => { clearTimeout(timer); signal?.removeEventListener('abort', done); resolve(); };
    const timer = setTimeout(done, ms);
    signal?.addEventListener('abort', done);
  });
}

/** The end of the next batch starting at ``start``: at most ``size`` products and ``MAX_BODY_BYTES`` bytes. */
export function batchEnd(items: UploadItem[], start: number, size: number): number {
  let bytes = BODY_OVERHEAD;
  let end = start;
  while (end < items.length && end - start < size) {
    bytes += items[end].bytes + (end > start ? 1 : 0); // the comma
    if (bytes > MAX_BODY_BYTES && end > start) break;
    end += 1;
  }
  return end;
}

const isQuota = (error: AdminApiError) => error.code === 'quota_exceeded';
const retryable = (error: AdminApiError) =>
  !isQuota(error) && [NETWORK_STATUS, 409, 429, 502, 503, 504].includes(error.status);

/** The API's reason for refusing one product. ``AdminApiError`` messages never include the values sent. */
const refusal = (error: AdminApiError) => error.message.replace(/^Check the form: /, '').replace(/\bproducts\.\d+\.?/g, '');

export async function uploadProducts(items: UploadItem[], options: UploadOptions): Promise<Outcome> {
  const { send, signal, onProgress, sleep = abortableSleep } = options;
  const rejected: Rejection[] = [];
  let imported = 0;
  let size = FIRST_BATCH;
  let sizeKnown = false;
  // Halves of a batch that was refused, sent before anything further.
  const split: UploadItem[][] = [];
  let next = 0;
  const report = (waitingSeconds: number | null = null) =>
    onProgress?.({ total: items.length, imported, rejected: rejected.length, waitingSeconds });
  const reject = (item: UploadItem, reason: string) => rejected.push({ row: item.row, productId: item.product.product_id, reason });
  const stopped = (kind: StopKind, message: string, batch: UploadItem[] = []): Outcome =>
    ({ imported, rejected, notSent: [...batch, ...split.flat(), ...items.slice(next)], stop: { kind, message } });
  const cancelled = (batch: UploadItem[] = []) => stopped('cancelled', 'The import was cancelled.', batch);

  while (split.length || next < items.length) {
    if (signal?.aborted) return cancelled();
    let batch = split.shift();
    if (!batch) {
      const end = batchEnd(items, next, size);
      batch = items.slice(next, end);
      next = end;
    }
    for (let retries = 0; ;) {
      try {
        const result = await send(batch.map((item) => item.product));
        if (!sizeKnown) { sizeKnown = true; if (!result.vectors) size = KEYWORD_BATCH; }
        const failed = new Set(result.failed);
        for (const item of batch) {
          if (failed.has(item.product.product_id)) reject(item, INDEX_REFUSED);
          else imported += 1;
        }
        break;
      } catch (failure) {
        if (!(failure instanceof AdminApiError)) return stopped('error', errorMessage(failure), batch);
        if (isQuota(failure)) return stopped('quota', failure.detail ?? failure.message, batch);
        if (failure.status === 401) return stopped('signed_out', failure.message, batch);
        if (failure.status === 422) {
          if (batch.length === 1) reject(batch[0], refusal(failure));
          else {
            const middle = Math.ceil(batch.length / 2);
            split.unshift(batch.slice(0, middle), batch.slice(middle));
          }
          break;
        }
        const wait = Math.max(1, failure.retryAfterSeconds ?? Math.min(2 ** retries, 16));
        if (!retryable(failure) || retries >= MAX_RETRIES || wait > MAX_WAIT_SECONDS) return stopped('error', failure.message, batch);
        retries += 1;
        report(wait);
        await sleep(wait * 1000, signal);
        if (signal?.aborted) return cancelled(batch);
        report();
      }
    }
    report();
  }
  return { imported, rejected, notSent: [], stop: null };
}
