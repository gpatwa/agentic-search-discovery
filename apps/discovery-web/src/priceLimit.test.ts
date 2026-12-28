import { describe, expect, it } from 'vitest';
import { priceLimitText } from './priceLimit';

describe('priceLimitText', () => {
  it.each([
    [{ lt: 500, gt: null, gte: null, lte: null }, 'under 500'],
    [{ gt: 50 }, 'over 50'],
    [{ gte: 0 }, 'at least 0'],
    [{ gte: 100, lte: 200 }, 'between 100 and 200'],
    [{ gt: 50, lt: 100 }, 'over 50 and under 100'],
  ])('%j reads %s', (limit, text) => expect(priceLimitText(limit, String)).toBe(text));
});
