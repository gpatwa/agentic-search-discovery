import { describe, expect, it } from 'vitest';
import { pkceChallenge, randomUrlSafe } from './pkce';

describe('pkce', () => {
  it('matches the RFC 7636 Appendix B vector', async () => {
    expect(await pkceChallenge('dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk')).toBe('E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM');
  });
  it('makes url-safe random strings', () => {
    const value = randomUrlSafe(32);
    expect(value).toHaveLength(43);
    expect(value).toMatch(/^[A-Za-z0-9_-]+$/);
  });
});
