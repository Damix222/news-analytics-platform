import type { ApiMode } from '../config';

/** Always visible in fixtures mode so synthetic data is never mistaken for real analytics. */
export function ModeBanner({ mode }: { mode: ApiMode }) {
  if (mode !== 'fixtures') return null;
  return (
    <div className="mode-banner" role="note">
      <strong>Синтетические данные.</strong> Режим фикстур: backend не используется, AI не вызывается, все компании,
      новости и выводы вымышлены.
    </div>
  );
}
