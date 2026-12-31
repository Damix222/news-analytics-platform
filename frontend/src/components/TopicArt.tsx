import type { ReactNode } from 'react';

/**
 * Illustrations drawn for the prototype, one per news topic: no photos, logos or emblems from
 * the sources. Decorative only; the topic itself is always written next to them.
 */
const ART: Record<string, { tone: string; shapes: ReactNode }> = {
  interest_rates: {
    tone: 'red',
    shapes: (
      <>
        <rect x="18" y="44" width="12" height="22" rx="3" className="art-soft" />
        <rect x="36" y="34" width="12" height="32" rx="3" className="art-soft" />
        <rect x="54" y="24" width="12" height="42" rx="3" className="art-main" />
        <circle cx="76" cy="22" r="9" className="art-paper" />
        <path d="M72 26l8-8M72.5 18.5h.01M79.5 25.5h.01" className="art-line" />
      </>
    ),
  },
  credit_conditions: {
    tone: 'blue',
    shapes: (
      <>
        <rect x="22" y="16" width="40" height="52" rx="6" className="art-paper" />
        <path d="M30 30h24M30 39h24M30 48h14" className="art-line" />
        <circle cx="66" cy="56" r="12" className="art-main" />
        <path d="M62 60l8-8M62.5 52.5h.01M69.5 59.5h.01" className="art-line art-line--light" />
      </>
    ),
  },
  liquidity: {
    tone: 'teal',
    shapes: (
      <>
        <ellipse cx="44" cy="58" rx="22" ry="7" className="art-soft" />
        <ellipse cx="44" cy="50" rx="22" ry="7" className="art-main" />
        <ellipse cx="44" cy="42" rx="22" ry="7" className="art-soft" />
        <path d="M70 18c6 8 9 13 9 17a9 9 0 0 1-18 0c0-4 3-9 9-17z" className="art-paper" />
      </>
    ),
  },
  strategy: {
    tone: 'violet',
    shapes: (
      <>
        <circle cx="46" cy="42" r="24" className="art-soft" />
        <circle cx="46" cy="42" r="15" className="art-paper" />
        <circle cx="46" cy="42" r="6" className="art-main" />
        <path d="M46 42l26-20M64 20l8 2-2 8" className="art-line" />
      </>
    ),
  },
  sector_outlook: {
    tone: 'amber',
    shapes: (
      <>
        <rect x="16" y="18" width="64" height="48" rx="6" className="art-paper" />
        <path d="M24 56l14-14 10 8 18-20" className="art-line art-line--main" />
        <circle cx="66" cy="30" r="4" className="art-main" />
      </>
    ),
  },
  regulation: {
    tone: 'slate',
    shapes: (
      <>
        <rect x="22" y="14" width="44" height="56" rx="6" className="art-paper" />
        <path d="M30 28h28M30 37h28M30 46h18" className="art-line" />
        <circle cx="66" cy="60" r="11" className="art-main" />
        <path d="M61 60l4 4 7-8" className="art-line art-line--light" />
      </>
    ),
  },
  transport: {
    tone: 'blue',
    shapes: (
      <>
        <rect x="12" y="28" width="44" height="28" rx="4" className="art-main" />
        <path d="M56 36h14l10 10v10H56z" className="art-soft" />
        <circle cx="26" cy="60" r="7" className="art-paper" />
        <circle cx="66" cy="60" r="7" className="art-paper" />
      </>
    ),
  },
  construction: {
    tone: 'amber',
    shapes: (
      <>
        <path d="M30 70V18h4v52M18 22h56" className="art-line art-line--main" />
        <path d="M62 22v12" className="art-line" />
        <rect x="56" y="34" width="12" height="9" rx="2" className="art-main" />
        <rect x="42" y="46" width="30" height="24" rx="3" className="art-paper" />
      </>
    ),
  },
  retail: {
    tone: 'red',
    shapes: (
      <>
        <path d="M24 32h44l-4 38H28z" className="art-main" />
        <path d="M36 32v-6a10 10 0 0 1 20 0v6" className="art-line art-line--main" />
        <rect x="56" y="18" width="22" height="14" rx="4" className="art-paper" />
      </>
    ),
  },
};

const FALLBACK = {
  tone: 'slate',
  shapes: (
    <>
      <rect x="16" y="18" width="60" height="48" rx="6" className="art-paper" />
      <rect x="24" y="26" width="20" height="16" rx="3" className="art-main" />
      <path d="M50 28h18M50 36h18M24 50h44M24 58h30" className="art-line" />
    </>
  ),
};

export function TopicArt({ topics, size = 'md' }: { topics: string[]; size?: 'md' | 'lg' }) {
  const art = ART[topics.find((t) => t in ART) ?? ''] ?? FALLBACK;
  return (
    <span className={`topic-art topic-art--${art.tone} topic-art--${size}`} aria-hidden="true">
      <svg viewBox="0 0 92 84" focusable="false">
        {art.shapes}
      </svg>
    </span>
  );
}
