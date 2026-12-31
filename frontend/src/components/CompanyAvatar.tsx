const GENERIC_WORDS = /^(синтетическая|компания|ооо|ао|пао|зао|ип)$/i;
const TONES = 4;

/** First letter that says something about the company: skips legal forms, generic words and ids. */
export function avatarLetter(name: string): string {
  const words = name.replace(/[«»"']/g, ' ').split(/\s+/).filter(Boolean);
  const word = words.find((w) => !GENERIC_WORDS.test(w) && /^\p{L}/u.test(w) && !/\d/.test(w)) ?? words[0] ?? '?';
  return word.charAt(0).toUpperCase();
}

/** Stable colour per company id, so the same company looks the same on every screen. */
function tone(id: string): number {
  // FNV-1a: close ids such as U_10101 and U_20202 still spread over the tones.
  let hash = 2166136261;
  for (const char of id) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619) >>> 0;
  return (hash % TONES) + 1;
}

export function CompanyAvatar({ name, id, size = 'md' }: { name: string; id: string; size?: 'md' | 'lg' }) {
  return (
    <span className={`avatar avatar--${size} avatar--tone-${tone(id)}`} aria-hidden="true">
      {avatarLetter(name)}
    </span>
  );
}
