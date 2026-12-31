/** Display formatting shared by screens. Never parses decimal strings into floats. */

const dateTimeFormat = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric',
  month: 'long',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  timeZone: 'Europe/Moscow',
});

/** `published_at` may be null: the contract forbids replacing it with fetched_at. */
export function formatDateTime(value: string | null): string {
  if (!value) return 'дата неизвестна';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'дата неизвестна' : `${dateTimeFormat.format(date)} МСК`;
}

/**
 * Revenue in rubles (RUB, 2025 per Q&A v0.2.1). The decimal string is shown
 * exactly as received: grouped integer part, all fractional digits, no float.
 * An all-zero fraction («218064000.0», «1000.000») is dropped as noise.
 */
export function formatRub(amount: string): string {
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(amount);
  if (!match) return 'сумма в неизвестном формате';
  const [, sign, whole = '', fraction] = match;
  const grouped = whole.replace(/^0+(?=\d)/, '').replace(/\B(?=(\d{3})+(?!\d))/g, '\u00a0');
  const shown = fraction && /[1-9]/.test(fraction) ? `,${fraction}` : '';
  return `${sign}${grouped}${shown}\u00a0₽`;
}

const SHORT_UNITS = [
  [12, 'трлн'],
  [9, 'млрд'],
  [6, 'млн'],
  [3, 'тыс.'],
] as const;

/**
 * Compact rubles for graph labels: «1,2 млн ₽». Works on the decimal string's digits, cuts
 * (never rounds up) to one decimal of the unit; amounts below a thousand are shown exactly.
 * Use formatRub wherever the exact amount matters.
 */
export function formatRubShort(amount: string): string {
  const match = /^(-?)(\d+)(?:\.\d+)?$/.exec(amount);
  if (!match) return formatRub(amount);
  const [, sign, rawWhole = ''] = match;
  const whole = rawWhole.replace(/^0+(?=\d)/, '');
  for (const [exponent, unit] of SHORT_UNITS) {
    if (whole.length <= exponent) continue;
    const head = whole.slice(0, whole.length - exponent).replace(/\B(?=(\d{3})+(?!\d))/g, '\u00a0');
    const tenth = whole[whole.length - exponent];
    return `${sign}${head}${tenth !== '0' ? `,${tenth}` : ''}\u00a0${unit}\u00a0₽`;
  }
  return formatRub(amount);
}

/** Compact amounts stop growing here: 10^15 ₽ and more is shown as «> 999 трлн ₽». */
const COMPACT_MAX_DIGITS = 15;

/**
 * formatRubShort with a bounded width, for tight spots such as graph tiles and line labels:
 * at most «999,9 трлн ₽». Larger amounts read «> 999 трлн ₽» («< −999 трлн ₽» below zero);
 * the exact amount stays in the details card and the table.
 */
export function formatRubCompact(amount: string): string {
  const match = /^(-?)0*(\d+)(?:\.(\d+))?$/.exec(amount);
  if (!match) return formatRubShort(amount);
  const [, sign, whole = '', fraction = ''] = match;
  if (whole.length > COMPACT_MAX_DIGITS)
    return sign ? '<\u00a0\u2212999\u00a0трлн\u00a0₽' : '>\u00a0999\u00a0трлн\u00a0₽';
  // Below a thousand formatRubShort keeps every fractional digit: cut to kopecks, never round up.
  if (whole.length <= 3 && fraction.length > 2) {
    const cut = `${sign}${whole}.${fraction.slice(0, 2)}`;
    if (/[1-9]/.test(whole + fraction.slice(0, 2)) || !/[1-9]/.test(fraction)) return formatRub(cut);
    // Less than a kopeck, but not zero.
    return sign ? '>\u00a0\u22120,01\u00a0₽' : '<\u00a00,01\u00a0₽';
  }
  return formatRubShort(amount);
}

/** First `max` characters of a text, cut on a word boundary. */
export function excerpt(text: string, max = 240): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= max) return clean;
  const cut = clean.slice(0, max);
  const space = cut.lastIndexOf(' ');
  return `${(space > max * 0.6 ? cut.slice(0, space) : cut).replace(/[\s,.;:—-]+$/, '')}…`;
}

/** «1 балл», «2 балла», «5 баллов». */
export function pointsLabel(points: number): string {
  const n = Math.abs(points) % 100;
  const last = n % 10;
  const word = n > 10 && n < 20 ? 'баллов' : last === 1 ? 'балл' : last >= 2 && last <= 4 ? 'балла' : 'баллов';
  return `${points} ${word}`;
}

/** Only http(s) links are rendered as clickable source links. */
export function safeHttpUrl(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : null;
  } catch {
    return null;
  }
}

/** Bank material older than this (from the reference date) is labelled as historical. */
export const HISTORICAL_AFTER_MONTHS = 12;

/** `documentDate` is `YYYY-MM-DD`; an unparsable date is treated as historical, never as current. */
export function isHistorical(documentDate: string, referenceAt: string): boolean {
  const doc = new Date(`${documentDate}T00:00:00Z`);
  const ref = new Date(referenceAt);
  if (Number.isNaN(doc.getTime()) || Number.isNaN(ref.getTime())) return true;
  const limit = new Date(ref);
  limit.setUTCMonth(limit.getUTCMonth() - HISTORICAL_AFTER_MONTHS);
  return doc < limit;
}
