import { describe, expect, it, vi } from 'vitest';
import { AdminApiError } from '../api/errors';
import type { LoadResponse } from '../api/types';
import { rejectedCsv, safeCell } from './report';
import { INDEX_REFUSED, MAX_RETRIES, abortableSleep, batchEnd, uploadProducts } from './upload';
import { MAX_BODY_BYTES, byteLength, type Product, type UploadItem } from './validate';

const item = (i: number, description?: string): UploadItem => {
  const product: Product = { product_id: `p${i}`, locale: 'us', title: 't', ...(description ? { description } : {}) };
  return { row: i + 2, product, bytes: byteLength(JSON.stringify(product)) };
};
const items = (n: number, description?: string) => Array.from({ length: n }, (_, i) => item(i, description));
const ok = (batch: Product[], vectors = false, failed: string[] = []): LoadResponse =>
  ({ received: batch.length, accepted: batch.length - failed.length, failed, vectors });
const fail = (status: number, retryAfter: number | null = null, code: string | null = null, message = `status ${status}`, detail: string | null = null) =>
  new AdminApiError(message, status, retryAfter, code, detail);
const noSleep = () => vi.fn(async (_ms: number, _signal?: AbortSignal) => {});

describe('batching', () => {
  it('sends 50 first, then 500 without vectors', async () => {
    const send = vi.fn(async (batch: Product[]) => ok(batch));
    const outcome = await uploadProducts(items(1200), { send });
    expect(send.mock.calls.map(([batch]) => batch.length)).toEqual([50, 500, 500, 150]);
    expect(outcome).toMatchObject({ imported: 1200, stop: null, notSent: [] });
  });

  it('stays at 50 with vectors', async () => {
    const send = vi.fn(async (batch: Product[]) => ok(batch, true));
    await uploadProducts(items(120), { send });
    expect(send.mock.calls.map(([batch]) => batch.length)).toEqual([50, 50, 20]);
  });

  it('keeps every body under the limit in UTF-8 bytes', async () => {
    const send = vi.fn(async (batch: Product[]) => ok(batch));
    const big = items(100, '漢'.repeat(20000)); // about 60 kB each, a third as many characters
    const outcome = await uploadProducts(big, { send });
    for (const [batch] of send.mock.calls) expect(byteLength(JSON.stringify({ products: batch }))).toBeLessThanOrEqual(MAX_BODY_BYTES);
    expect(send.mock.calls[0][0]).toHaveLength(14);
    expect(outcome.imported).toBe(100);
  });

  it('counts commas and the envelope exactly', () => {
    const half = { row: 1, product: item(0).product, bytes: (MAX_BODY_BYTES - 16) / 2 };
    expect(batchEnd([half, half], 0, 50)).toBe(2);
    expect(batchEnd([half, { ...half, bytes: half.bytes + 1 }], 0, 50)).toBe(1);
  });
});

describe('failures', () => {
  it.each([0, 409, 429, 502, 503, 504])('retries status %i, honouring Retry-After', async (status) => {
    const send = vi.fn(async (batch: Product[]) => ok(batch)).mockRejectedValueOnce(fail(status, 5));
    const sleep = noSleep();
    const progress = vi.fn();
    const outcome = await uploadProducts(items(2), { send, sleep, onProgress: progress });
    expect(sleep).toHaveBeenCalledWith(5000, undefined);
    expect(progress.mock.calls.map(([p]) => p.waitingSeconds)).toContain(5);
    expect(outcome).toMatchObject({ imported: 2, stop: null });
  });

  it('gives up after a bounded number of tries', async () => {
    const send = vi.fn(async (): Promise<LoadResponse> => { throw fail(503); });
    const sleep = noSleep();
    const outcome = await uploadProducts(items(60), { send, sleep });
    expect(send).toHaveBeenCalledTimes(MAX_RETRIES + 1);
    expect(sleep.mock.calls.map(([ms]) => ms)).toEqual([1000, 2000, 4000, 8000, 16000]);
    expect(outcome.stop?.kind).toBe('error');
    expect(outcome.notSent).toHaveLength(60);
  });

  it.each([409, 429])('stops on a quota refusal (%i) with the server message', async (status) => {
    const send = vi.fn(async (batch: Product[]) => ok(batch))
      .mockResolvedValueOnce(ok(items(50).map((i) => i.product)))
      .mockRejectedValueOnce(fail(status, null, 'quota_exceeded', 'x', "This load would take the account past the free plan's limit of 50 products."));
    const sleep = noSleep();
    const outcome = await uploadProducts(items(80), { send, sleep });
    expect(sleep).not.toHaveBeenCalled();
    expect(outcome.stop).toEqual({ kind: 'quota', message: "This load would take the account past the free plan's limit of 50 products." });
    expect(outcome.imported).toBe(50);
    expect(outcome.notSent).toHaveLength(30);
  });

  it('splits a refused batch to find the bad rows', async () => {
    const send = vi.fn(async (batch: Product[]) => {
      if (batch.some((p) => p.product_id === 'p3' || p.product_id === 'p40')) throw fail(422, null, null, 'Check the form: products.3.title: too long.');
      return ok(batch);
    });
    const outcome = await uploadProducts(items(60), { send });
    expect(outcome.rejected.map((r) => r.productId)).toEqual(['p3', 'p40']);
    expect(outcome.rejected[0].reason).toBe('title: too long.');
    expect(outcome).toMatchObject({ imported: 58, stop: null });
  });

  it('records products the index refused', async () => {
    const outcome = await uploadProducts(items(3), { send: async (batch) => ok(batch, false, ['p1']) });
    expect(outcome.rejected).toEqual([{ row: 3, productId: 'p1', reason: INDEX_REFUSED }]);
    expect(outcome.imported).toBe(2);
  });

  it('stops on 401 and on other errors without retrying', async () => {
    for (const [status, kind] of [[401, 'signed_out'], [500, 'error']] as const) {
      const send = vi.fn(async (): Promise<LoadResponse> => { throw fail(status); });
      const outcome = await uploadProducts(items(3), { send });
      expect(send).toHaveBeenCalledTimes(1);
      expect(outcome.stop?.kind).toBe(kind);
      expect(outcome.notSent).toHaveLength(3);
    }
  });
});

describe('cancel', () => {
  it('finishes the batch in flight and sends no more', async () => {
    const controller = new AbortController();
    const send = vi.fn(async (batch: Product[]) => { controller.abort(); return ok(batch); });
    const outcome = await uploadProducts(items(120), { send, signal: controller.signal });
    expect(send).toHaveBeenCalledTimes(1);
    expect(outcome).toMatchObject({ imported: 50, stop: { kind: 'cancelled' } });
    expect(outcome.notSent).toHaveLength(70);
  });

  it('interrupts a wait', async () => {
    const controller = new AbortController();
    const send = vi.fn(async (): Promise<LoadResponse> => { throw fail(503, 100); });
    const pending = uploadProducts(items(2), {
      send, signal: controller.signal,
      sleep: (ms, signal) => { const wait = abortableSleep(ms, signal); controller.abort(); return wait; },
    });
    await expect(pending).resolves.toMatchObject({ imported: 0, stop: { kind: 'cancelled' } });
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe('rejected rows file', () => {
  it.each(['=1+1', '+1', '-1', '@x', '\tx', '\rx'])('defuses %j', (value) => expect(safeCell(value)).toBe(`'${value}`));

  it('leaves ordinary text, quotes every cell and sorts by row', () => {
    expect(safeCell('a=b')).toBe('a=b');
    expect(rejectedCsv([{ row: 3, productId: '=cmd()', reason: 'a "b", c' }, { row: 2, productId: 'x', reason: 'r' }]))
      .toBe('row,product_id,reason\r\n"2","x","r"\r\n"3","\'=cmd()","a ""b"", c"\r\n');
  });
});
