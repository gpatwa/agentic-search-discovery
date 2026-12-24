/**
 * A failed console request, with a plain message for people. The message is built from the status and the API's own
 * ``detail`` text only; it never contains the API key, request headers or the request body.
 */
export class AdminApiError extends Error {
  readonly status: number;
  /** Seconds to wait before retrying, from ``Retry-After`` on a 429 (or 409/503 when sent). */
  readonly retryAfterSeconds: number | null;
  /** The API's ``code``, such as ``quota_exceeded``, and its ``detail`` when that is plain text. */
  readonly code: string | null;
  readonly detail: string | null;
  constructor(message: string, status: number, retryAfterSeconds: number | null = null, code: string | null = null, detail: string | null = null) {
    super(message);
    this.code = code;
    this.detail = detail;
    this.name = 'AdminApiError';
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

/** Status 0: the request never got an answer (network down, wrong origin, CORS). */
export const NETWORK_STATUS = 0;

export function parseRetryAfter(value: string | null, now: number = Date.now()): number | null {
  if (value === null || value.trim() === '') return null;
  const seconds = Number(value);
  if (Number.isFinite(seconds)) return seconds >= 0 ? Math.ceil(seconds) : null;
  const when = Date.parse(value); // an HTTP date
  return Number.isNaN(when) ? null : Math.max(0, Math.ceil((when - now) / 1000));
}

export function waitText(seconds: number): string {
  if (seconds < 60) return `${seconds} ${seconds === 1 ? 'second' : 'seconds'}`;
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 120) return `${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
  const hours = Math.ceil(minutes / 60);
  return `${hours} hours`;
}

type ValidationItem = { loc?: unknown; msg?: unknown };

/** FastAPI's 422 ``detail`` is a string or a list of ``{loc, msg, input}``. ``input`` is never shown. */
function validationText(detail: unknown): string | null {
  if (typeof detail === 'string') return detail;
  if (!Array.isArray(detail)) return null;
  const lines = detail
    .filter((item): item is ValidationItem => typeof item === 'object' && item !== null)
    .map((item) => {
      const loc = Array.isArray(item.loc) ? item.loc.filter((part) => part !== 'body' && part !== 'query').join('.') : '';
      const msg = typeof item.msg === 'string' ? item.msg.replace(/^Value error, /, '') : '';
      return msg ? (loc ? `${loc}: ${msg}` : msg) : '';
    })
    .filter(Boolean);
  return lines.length ? lines.slice(0, 5).join('; ') : null;
}

const shortDetail = (detail: unknown): string | null =>
  typeof detail === 'string' && detail.trim() && detail.length <= 300 ? detail.trim() : null;

const sentence = (text: string): string => (/[.!?]$/.test(text) ? text : `${text}.`);

/** The plain message for a non-success status. ``detail`` is the parsed ``detail`` field of the JSON body, if any. */
export function messageFor(status: number, detail: unknown, retryAfterSeconds: number | null): string {
  switch (status) {
    case NETWORK_STATUS:
      return 'Could not reach the API. Check that the API is running and that this page is served from the same origin (the /api proxy).';
    case 401:
      return 'The API did not accept this key. It may have been revoked. Sign in again with a secret key.';
    case 403:
      return 'This key is not allowed to do that. The console needs a secret key (dsk_), not a public key.';
    case 404: {
      const text = shortDetail(detail);
      return text && text !== 'Not Found' ? `${sentence(text)} It may have been deleted already; refresh the page.` : 'Not found. It may have been deleted already; refresh the page.';
    }
    case 409: {
      const text = shortDetail(detail);
      return text ? `Conflict: ${sentence(text)}` : 'That conflicts with something that already exists.';
    }
    case 422: {
      const text = validationText(detail);
      return text ? `Check the form: ${sentence(text)}` : 'Check the form: the API rejected some values.';
    }
    case 429:
      return retryAfterSeconds !== null
        ? `Too many requests, or the monthly limit is reached. Try again in ${waitText(Math.max(1, retryAfterSeconds))}.`
        : 'Too many requests, or the monthly limit is reached. Try again later.';
    case 503: {
      const text = shortDetail(detail);
      return text ? `Unavailable: ${sentence(text)} Try again shortly.` : 'The service is unavailable right now. Try again shortly.';
    }
    default:
      return status >= 500 ? 'The API failed to answer. Try again shortly.' : `The request failed (status ${status}).`;
  }
}

export function errorMessage(error: unknown): string {
  return error instanceof AdminApiError ? error.message : 'Something went wrong. Try again.';
}
