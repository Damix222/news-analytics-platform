import type { ReactNode } from 'react';
import { ApiError, NetworkError } from '../api';
import { RolePicker } from './RolePicker';

export function LoadingState({ label = 'Загрузка…' }: { label?: string }) {
  return (
    <div className="state" role="status" aria-live="polite">
      <span className="state__spinner" aria-hidden="true" />
      {label}
    </div>
  );
}

export function EmptyState({ title, hint, children }: { title: string; hint?: string; children?: ReactNode }) {
  return (
    <div className="state state--empty">
      <p className="state__title">{title}</p>
      {hint && <p className="state__hint">{hint}</p>}
      {children}
    </div>
  );
}

/** Codes with a fixed meaning win over the generic text for their HTTP status. */
const ERROR_CODE_TEXTS: Record<string, { title: string; hint: string }> = {
  analysis_execution_disabled: {
    title: 'Анализ на сервере выключен',
    hint: 'Сервер запущен без исполнения анализа, задание не создано. Попросите команду включить демо-исполнение анализа.',
  },
  analysis_queue_full: {
    title: 'Очередь анализа заполнена',
    hint: 'Сервер уже выполняет максимум заданий, новое не создано. Повторите через минуту.',
  },
  analysis_already_active: {
    title: 'Анализ уже выполняется',
    hint: 'Анализ этой новости для компании уже запущен, например в другой вкладке. Второй не создаём.',
  },
  graph_analysis_overlay_not_enabled: {
    title: 'Подсветка графа по анализу пока недоступна',
    hint: 'Сервер ещё не умеет накладывать результат анализа на граф. Сам финансовый граф от этого не ломается.',
  },
  group_analysis_not_enabled: {
    title: 'Групповой анализ пока недоступен',
    hint: 'Сейчас анализ строится только по одной компании.',
  },
};

/** Russian title and explanation for any thrown value; no technical codes. */
export function describeError(error: unknown): { title: string; hint: string } {
  if (error instanceof NetworkError) {
    return { title: 'Нет связи с сервером', hint: 'Не удалось подключиться к серверу. Попробуйте ещё раз позже.' };
  }
  if (!(error instanceof ApiError)) {
    return { title: 'Что-то пошло не так', hint: 'Непредвиденная ошибка интерфейса. Обновите страницу.' };
  }
  const byCode = ERROR_CODE_TEXTS[error.code];
  if (byCode) return byCode;
  switch (error.status) {
    case 401:
      return { title: 'Выберите демо-роль', hint: 'Сервер не знает, от чьего имени идёт запрос.' };
    case 403:
      return { title: 'Нет доступа', hint: 'У выбранной роли нет доступа к этой компании.' };
    case 404:
      return { title: 'Не найдено', hint: 'Данных нет на сервере или они недоступны выбранной роли.' };
    case 409:
      return { title: 'Действие пока недоступно', hint: error.message };
    case 422:
      return { title: 'Некорректный запрос', hint: 'Сервер отклонил параметры запроса. Сообщите команде.' };
    case 501:
      return { title: 'Функция на сервере не подключена', hint: 'Сервер ответил, что эта функция ещё не реализована.' };
    case 503:
      return {
        title: 'Сервис временно недоступен',
        // http_503 is the generic envelope; any other code carries a specific backend message.
        hint: error.code === 'http_503' ? 'Каталог или хранилище на сервере ещё не готовы. Попробуйте позже.' : error.message,
      };
    default:
      return { title: 'Не удалось загрузить данные', hint: error.message };
  }
}

export function ErrorState({
  error,
  onRetry,
  describe = describeError,
}: {
  error: unknown;
  onRetry?: () => void;
  /** Screen-specific texts; defaults to describeError. */
  describe?: (error: unknown) => { title: string; hint: string };
}) {
  // 401 has a single fix: choose a role. The page reloads once the role changes.
  if (error instanceof ApiError && error.status === 401) return <RolePicker />;

  const { title, hint } = describe(error);
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <div className="state state--error" role="alert">
      <p className="state__title">{title}</p>
      <p className="state__hint">{hint}</p>
      {requestId && <p className="state__meta">Код запроса для команды: {requestId}</p>}
      {onRetry && (
        <button type="button" className="button button--secondary" onClick={onRetry}>
          Повторить
        </button>
      )}
    </div>
  );
}
