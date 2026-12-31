import { RELEVANCE_FEATURE_LABELS, RELEVANCE_LEVEL_LABELS, topicLabel } from '../api/dictionaries';
import type { RankedNews, RelevanceFeature, RelevanceLevel } from '../api/types';
import { pointsLabel, safeHttpUrl } from '../format';
import { Icon } from './Icon';
import { SourceRefChip } from './SourceDrawer';

export function RelevanceBadge({ level }: { level: RelevanceLevel }) {
  return <span className={`badge badge--${level}`}>{RELEVANCE_LEVEL_LABELS[level]}</span>;
}

export function TopicChips({ topics }: { topics: string[] }) {
  if (topics.length === 0) return <span className="chip chip--muted">Тема не определена</span>;
  return (
    <>
      {topics.map((topic) => (
        <span key={topic} className="chip">
          {topicLabel(topic)}
        </span>
      ))}
    </>
  );
}

export function SourceLink({ url }: { url: string }) {
  const href = safeHttpUrl(url);
  if (!href) return <span className="muted">Ссылка на первоисточник некорректна</span>;
  return (
    <a className="source-link" href={href} target="_blank" rel="noopener noreferrer">
      Открыть первоисточник
      <Icon name="external" size={16} />
    </a>
  );
}

/** What each ranking feature means for the reader, in one phrase. Matching only, never consequences. */
export const REASON_PHRASES: Record<RelevanceFeature, string> = {
  industry_match: 'Про отрасль компании',
  product_match: 'Касается продукта банка у компании',
  counterparty_match: 'Упоминает контрагента компании',
  region_match: 'Про регион компании',
  role_priority: 'Важная тема для вашей роли',
  freshness: 'Свежая публикация',
};

/** One line of plain reasons, each feature once, strongest first. */
export function ReasonsLine({ item }: { item: RankedNews }) {
  const seen = new Set<RelevanceFeature>();
  const features = [...item.relevance_reasons]
    .sort((a, b) => b.points - a.points)
    .map((r) => r.feature)
    .filter((f) => !seen.has(f) && seen.add(f) && f in REASON_PHRASES);
  if (features.length === 0) return null;
  return (
    <ul className="reasons-line" aria-label="Почему новость в ленте">
      {features.map((f) => (
        <li key={f}>
          <Icon name="check" size={16} />
          {REASON_PHRASES[f]}
        </li>
      ))}
    </ul>
  );
}

/** ranker_v1 reasons in detail. rank_score is a sort heuristic, never a probability. */
export function RelevanceReasons({ item, open = false }: { item: RankedNews; open?: boolean }) {
  if (item.relevance_reasons.length === 0) {
    return (
      <p className="reasons__empty">Совпадений с профилем компании не найдено: новость показана без приоритета.</p>
    );
  }
  return (
    <details className="reasons" open={open}>
      <summary>Как отбирали эту новость</summary>
      <ul>
        {item.relevance_reasons.map((reason, index) => (
          <li key={`${reason.feature}-${index}`}>
            <strong>{RELEVANCE_FEATURE_LABELS[reason.feature] ?? 'Другой признак'}:</strong> {reason.explanation}{' '}
            <span className="muted">(+{pointsLabel(reason.points)})</span>
            {reason.source_ref && (
              <>
                {' '}
                <SourceRefChip sourceRef={reason.source_ref} />
              </>
            )}
          </li>
        ))}
      </ul>
      <p className="reasons__note">
        Итого {pointsLabel(item.rank_score)} — это порядок сортировки ленты по правилам, а не вывод AI, вероятность
        события или прогноз последствий.
      </p>
    </details>
  );
}
