import { describe, expect, it } from 'vitest';
import { formatRub, formatRubCompact, formatRubShort } from './format';

const nbsp = (text: string) => text.replace(/ /g, '\u00a0');

describe('formatRub', () => {
  it('keeps every fractional digit of the decimal string', () => {
    expect(formatRub('16461799989.50')).toBe(nbsp('16 461 799 989,50 ₽'));
    expect(formatRub('123456789012345678901234567890.123456789')).toBe(
      nbsp('123 456 789 012 345 678 901 234 567 890,123456789 ₽'),
    );
  });

  it('formats whole, small and negative amounts', () => {
    expect(formatRub('1000')).toBe(nbsp('1 000 ₽'));
    expect(formatRub('0.05')).toBe(nbsp('0,05 ₽'));
    expect(formatRub('-2500.5')).toBe(nbsp('-2 500,5 ₽'));
  });

  it('drops an all-zero fraction but keeps any other fraction as is', () => {
    expect(formatRub('218064000.0')).toBe(nbsp('218 064 000 ₽'));
    expect(formatRub('1000.000')).toBe(nbsp('1 000 ₽'));
    expect(formatRub('0.00')).toBe(nbsp('0 ₽'));
    expect(formatRub('16461799989.37')).toBe(nbsp('16 461 799 989,37 ₽'));
    expect(formatRub('100.10')).toBe(nbsp('100,10 ₽'));
    expect(formatRub('999999999999999999999999999999.00000001')).toBe(
      nbsp('999 999 999 999 999 999 999 999 999 999,00000001 ₽'),
    );
  });

  it('does not guess on unexpected input', () => {
    expect(formatRub('1e9')).toBe('сумма в неизвестном формате');
  });
});

describe('formatRubCompact', () => {
  it('keeps the short form up to 999,9 трлн and bounds anything larger', () => {
    expect(formatRubCompact('1299999.99')).toBe(nbsp('1,2 млн ₽'));
    expect(formatRubCompact('999999999999999.99')).toBe(nbsp('999,9 трлн ₽'));
    expect(formatRubCompact('1000000000000000')).toBe(nbsp('> 999 трлн ₽'));
    // The contract fixture's 30-digit amount.
    expect(formatRubCompact('999999999999999999999999999999.00000001')).toBe(nbsp('> 999 трлн ₽'));
    expect(formatRubCompact('-5000000000000000.5')).toBe(nbsp('< \u2212999 трлн ₽'));
    expect(formatRubCompact('-472300000')).toBe(nbsp('-472,3 млн ₽'));
    expect(formatRubCompact('abc')).toBe(formatRub('abc'));
    // Below a thousand: kopecks at most, cut and never rounded up.
    expect(formatRubCompact('999.99999999')).toBe(nbsp('999,99 ₽'));
    expect(formatRubCompact('12.5')).toBe(nbsp('12,5 ₽'));
    expect(formatRubCompact('0.00000001')).toBe(nbsp('< 0,01 ₽'));
    expect(formatRubCompact('-0.00000001')).toBe(nbsp('> \u22120,01 ₽'));
    // An exact zero (a balance of equal sums) stays zero.
    expect(formatRubCompact('0.00000000')).toBe(nbsp('0 ₽'));
  });
});

describe('formatRubShort', () => {
  it('cuts to one decimal of the unit without floats or rounding up', () => {
    expect(formatRubShort('1299999.99')).toBe(nbsp('1,2 млн ₽'));
    expect(formatRubShort('50000')).toBe(nbsp('50 тыс. ₽'));
    expect(formatRubShort('125000.50')).toBe(nbsp('125 тыс. ₽'));
    expect(formatRubShort('16461799989.50')).toBe(nbsp('16,4 млрд ₽'));
    expect(formatRubShort('999999999999999999999999999999.00000001')).toBe(nbsp('999 999 999 999 999 999,9 трлн ₽'));
  });

  it('shows small and unparsable amounts like formatRub', () => {
    expect(formatRubShort('999.99')).toBe(nbsp('999,99 ₽'));
    expect(formatRubShort('0001000')).toBe(nbsp('1 тыс. ₽'));
    expect(formatRubShort('999.0')).toBe(nbsp('999 ₽'));
    expect(formatRubShort('218064000.0')).toBe(nbsp('218 млн ₽'));
    expect(formatRubShort('1e9')).toBe('сумма в неизвестном формате');
  });
});
