// The console's sign-in: the merchandiser pastes the account's secret API key. It is kept in sessionStorage only, so
// it is gone when the tab closes, and "Sign out" removes it. It never goes to localStorage, a URL, logs or messages.

export const KEY_STORAGE_NAME = 'discovery.admin.apiKey';
const SECRET_PREFIX = 'dsk_';
const PUBLIC_PREFIX = 'dpk_';

export type KeyStore = { read(): string | null; save(key: string): void; clear(): void };

export function createKeyStore(storage: Storage | null = safeSessionStorage()): KeyStore {
  let memory: string | null = null; // only when sessionStorage is unavailable (private mode quirks): lost on reload
  return {
    read: () => {
      if (!storage) return memory;
      try { return storage.getItem(KEY_STORAGE_NAME); } catch { return memory; }
    },
    save: (key) => {
      memory = key;
      if (!storage) return;
      try { storage.setItem(KEY_STORAGE_NAME, key); memory = null; } catch { /* keep it in memory only */ }
    },
    clear: () => {
      memory = null;
      if (!storage) return;
      try { storage.removeItem(KEY_STORAGE_NAME); } catch { /* nothing stored */ }
    },
  };
}

function safeSessionStorage(): Storage | null {
  try { return typeof window === 'undefined' ? null : window.sessionStorage; } catch { return null; }
}

/** Why a pasted key cannot be used, or null if it looks like a secret key. The message never repeats the key. */
export function keyRefusal(raw: string): string | null {
  const key = raw.trim();
  if (!key) return 'Paste your secret API key.';
  if (key.startsWith(PUBLIC_PREFIX)) {
    return 'That is a public key (it starts with dpk_). Public keys can only search and send events. Paste a secret key, which starts with dsk_.';
  }
  if (!key.startsWith(SECRET_PREFIX) || /\s/.test(key) || key.length > 128) {
    return 'That does not look like a secret API key. Secret keys start with dsk_ and have no spaces.';
  }
  return null;
}

/** The last six characters, which the API also uses as the key's hint. */
export const hintOf = (key: string): string => key.slice(-6);
