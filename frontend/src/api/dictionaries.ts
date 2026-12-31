/**
 * Human-readable labels for contract values. Lists of topics and error codes
 * are open (not agreed as closed enums yet), so lookups always fall back.
 */
import type {
  AgentTrace,
  AnalysisState,
  BankEvidence,
  ClaimKind,
  JobState,
  LlmMode,
  NodeAttention,
  ProductFlag,
  RelevanceFeature,
  RelevanceLevel,
  Role,
} from './types';

export const ROLE_LABELS: Record<Role, string> = { ceo: 'Генеральный директор', cfo: 'Финансовый директор' };

export const LLM_MODE_LABELS: Record<LlmMode, string> = {
  live: 'Live AI',
  mock: 'Mock — не настоящий AI',
  replay: 'Replay — записанный ответ',
};

export const RELEVANCE_LEVEL_LABELS: Record<RelevanceLevel, string> = {
  high: 'Высокая значимость',
  medium: 'Средняя значимость',
  low: 'Низкая значимость',
};

export const RELEVANCE_FEATURE_LABELS: Record<RelevanceFeature, string> = {
  industry_match: 'Отрасль компании',
  product_match: 'Банковский продукт',
  counterparty_match: 'Контрагент',
  region_match: 'Регион',
  role_priority: 'Приоритет для роли',
  freshness: 'Свежесть',
};

/** ranker_v1 topic dictionary, see backend/app/modules/news/mapping.py (TOPIC_PATTERNS). */
export const TOPIC_LABELS: Record<string, string> = {
  interest_rates: 'Процентные ставки',
  credit_conditions: 'Условия кредитования',
  liquidity: 'Ликвидность',
  strategy: 'Стратегия',
  sector_outlook: 'Прогноз по отрасли',
  regulation: 'Регулирование и санкции',
  transport: 'Транспорт и грузоперевозки',
  construction: 'Строительство',
  retail: 'Розничная торговля',
};

/** Unknown topics get a neutral label instead of a technical code. */
export const topicLabel = (topic: string) => TOPIC_LABELS[topic] ?? 'Другая тема';

/** CL_TYPE values as written in the CSV (CLOSE_CLIENT, not CLOSED_CLIENT). */
export const CLIENT_TYPE_LABELS: Record<string, string> = {
  CLIENT: 'клиент банка',
  PROSPECT: 'потенциальный клиент',
  CLOSE_CLIENT: 'бывший клиент',
};

export const clientTypeLabel = (value: string) => CLIENT_TYPE_LABELS[value] ?? 'статус клиента не распознан';

/** Known error codes. Unknown codes are fine: the UI shows the backend `message`. */
export const KNOWN_ERROR_CODES = {
  validation_error: 'validation_error',
  internal_error: 'internal_error',
  company_access_denied: 'company_access_denied',
  group_analysis_not_enabled: 'group_analysis_not_enabled',
  llm_quota_exhausted: 'llm_quota_exhausted',
  interrupted_by_restart: 'interrupted_by_restart',
  analysis_already_active: 'analysis_already_active',
  analysis_queue_full: 'analysis_queue_full',
  analysis_execution_disabled: 'analysis_execution_disabled',
} as const;

/**
 * Russian reason for `AnalysisStatus.error.code` of a failed analysis (BE-06A mapping in
 * backend/app/modules/analyses/service.py and recovery). Unknown codes show the backend `message`.
 */
export const ANALYSIS_FAILURE_REASONS: Record<string, string> = {
  interrupted_by_restart: 'Сервер перезапустился во время анализа, результат не сохранён.',
  news_empty: 'В новости недостаточно текста для анализа.',
  insufficient_context: 'Недостаточно подтверждённых сведений о компании для анализа.',
  invalid_analysis_request: 'Сервер отклонил входные данные анализа.',
  runtime_unavailable: 'Хранилище анализа на сервере было временно недоступно.',
  analysis_execution_failed: 'Сервер не смог выполнить или проверить анализ.',
  llm_error: 'Модель AI не ответила или не настроена на сервере, результат не сформирован.',
  llm_unusable_answer: 'Модель AI вернула непригодный ответ, результат не сформирован.',
};

/** TaskError.code of a failed clarifying question (backend/app/modules/questions). */
export const QUESTION_FAILURE_REASONS: Record<string, string> = {
  insufficient_context: 'В анализе нет утверждений, на которые можно опереться для ответа. Переформулируйте вопрос.',
  interrupted_by_restart: 'Сервер перезапустился, пока готовил ответ. Задайте вопрос ещё раз.',
  llm_error: 'Модель AI не ответила или не настроена на сервере, ответ не сформирован.',
  llm_unusable_answer: 'Модель AI вернула непригодный ответ, ответ не сформирован.',
  llm_quota_exhausted: 'Исчерпан лимит запросов к модели AI. Повторите позже.',
  question_execution_failed: 'Сервер не смог подготовить ответ.',
};

export const ANALYSIS_STATE_LABELS: Record<AnalysisState, string> = {
  queued: 'В очереди',
  planning: 'Планирование',
  running: 'Выполняется',
  verifying: 'Проверка источников',
  completed: 'Готово',
  failed: 'Ошибка',
};

export const TRACE_PHASE_LABELS: Record<AgentTrace['phase'], string> = {
  planning: 'Планирование',
  tool_call: 'Вызов инструмента',
  verification: 'Проверка',
  revision: 'Доработка',
  finalization: 'Итог',
};

export const TRACE_STATUS_LABELS: Record<AgentTrace['status'], string> = {
  // A step stays `started` while the server is still executing it.
  started: 'Выполняется',
  succeeded: 'Выполнен',
  failed: 'Ошибка',
};

/** Unreviewed and rejected fragments are never a bank position (ARCHITECTURE §OCR). */
export const REVIEW_STATUS_LABELS: Record<BankEvidence['review_status'], string> = {
  unreviewed: 'Фрагмент не проверен, не является позицией банка',
  reviewed: 'Фрагмент проверен по изображению страницы',
  rejected: 'Фрагмент отклонён при проверке и не используется как основание',
};

export const EXTRACTION_METHOD_LABELS: Record<BankEvidence['extraction_method'], string> = {
  ocr: 'распознан OCR',
  text_layer: 'текстовый слой PDF',
};

export const JOB_STATE_LABELS: Record<JobState, string> = {
  queued: 'В очереди',
  running: 'Выполняется',
  completed: 'Готово',
  failed: 'Ошибка',
};

export const CLAIM_KIND_LABELS: Record<ClaimKind, string> = {
  news_fact: 'Факт из новости',
  company_fact: 'Факт из профиля компании',
  payment_fact: 'Факт о платежах',
  bank_analysis: 'Материал Альфа-Банка',
  ai_hypothesis: 'Гипотеза AI',
};

export const NODE_ATTENTION_LABELS: Record<NodeAttention, string> = {
  not_assessed: 'Не оценивалось',
  flagged: 'Требует внимания',
  no_signal: 'Сигнал не обнаружен',
  insufficient_data: 'Недостаточно данных',
};

export const PRODUCT_FLAG_LABELS: Record<ProductFlag, string> = {
  rko: 'РКО',
  gar: 'Гарантии',
  loa: 'Кредиты',
  lea: 'Лизинг',
  dep: 'Депозиты',
  zpp: 'Зарплатный проект',
  factoring: 'Факторинг',
};

/** df_Uid_data_hack.csv fields (DATA_CONTRACTS §2.1), for `company:{id}:{csv_field}` refs. */
export const CSV_FIELD_LABELS: Record<string, string> = {
  SYNTHETIC_U: 'Идентификатор компании',
  ORG_TYPE: 'Тип организации',
  OKFS_NAME: 'Форма собственности',
  COMPANY_AGE_YEARS_GRADATION: 'Возраст компании',
  ECO_MARK_LABEL: 'Стадия развития',
  MAINOKVED_CODE: 'Основной ОКВЭД',
  MAINOKVED_NAME: 'Основной вид деятельности',
  NEGATIVEMARK: 'Признак собственника',
  AMOUNT_WORKERS_FNS_GRADATION: 'Численность (ФНС)',
  AMOUNT_WORKERS_SPARK_GRADATION: 'Численность (СПАРК)',
  CL_TYPE: 'Статус клиента',
  CL_PRODUCT_RKO_MARK: 'Расчётно-кассовое обслуживание',
  CL_PRODUCT_GAR_MARK: 'Гарантии',
  CL_PRODUCT_LOA_MARK: 'Кредитный продукт',
  CL_PRODUCT_LEA_MARK: 'Лизинг',
  CL_PRODUCT_DEP_MARK: 'Депозиты',
  CL_PRODUCT_ZPP_MARK: 'Зарплатный проект',
  FTS_FLAG: 'Данные ФТС',
  FTS_COUNTRY_NAME: 'Страна (ФТС)',
  FACTORING_MARK: 'Факторинг',
  REVENUE_COMPANY: 'Годовая выручка',
  GROUP_ID: 'Группа компаний',
  CITY: 'Город регистрации',
  REGION: 'Регион регистрации',
};

/**
 * Catalog data-quality warnings start with the CSV column name («AMOUNT_WORKERS_SPARK_GRADATION: значение
 * отсутствует»). Replace a known column with its label; the rest of the backend text stays as is.
 */
export function dataQualityWarningText(warning: string): string {
  return warning.replace(/^([A-Z][A-Z0-9_]*)(?=[:\s])/, (field) => CSV_FIELD_LABELS[field] ?? field);
}

export type ParsedSourceRef =
  | { kind: 'news'; newsId: string }
  | { kind: 'company'; companyId: string; field: string | null }
  | { kind: 'payment'; edgeId: string }
  | { kind: 'bank'; evidenceId: string }
  | { kind: 'unknown'; raw: string };

/** Parses `news:{id}`, `company:{id}[:{csv_field}]`, `payment:{edge_id}`, `bank:{evidence_id}`. */
export function parseSourceRef(ref: string): ParsedSourceRef {
  const [prefix, ...rest] = ref.split(':');
  const value = rest.join(':');
  if (!value) return { kind: 'unknown', raw: ref };
  switch (prefix) {
    case 'news':
      return { kind: 'news', newsId: value };
    case 'company': {
      const [companyId = '', field] = rest;
      return { kind: 'company', companyId, field: field ?? null };
    }
    case 'payment':
      return { kind: 'payment', edgeId: value };
    case 'bank':
      return { kind: 'bank', evidenceId: value };
    default:
      return { kind: 'unknown', raw: ref };
  }
}
