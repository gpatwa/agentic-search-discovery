// Long work is written as generators that yield now and then, so the page can run them without freezing and tests can
// run them in one go.

export type Steps<T> = Generator<void, T, void>;

export function drain<T>(steps: Steps<T>): T {
  for (;;) {
    const next = steps.next();
    if (next.done) return next.value;
  }
}

/** Runs ``steps``, giving the browser a turn at each yield. Resolves to null when ``signal`` is aborted. */
export async function runChunked<T>(steps: Steps<T>, signal?: AbortSignal): Promise<T | null> {
  for (;;) {
    if (signal?.aborted) return null;
    const next = steps.next();
    if (next.done) return next.value;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}
