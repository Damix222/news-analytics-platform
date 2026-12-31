import type { ErrorResponse, ValidationIssue } from './types';

/** The backend answered with a non-2xx status (or with an unreadable body). */
export class ApiError extends Error {
  readonly status: number;
  /** Backend `error.code`, e.g. `company_access_denied`; `http_<status>` if the body is not an envelope. */
  readonly code: string;
  readonly details: ValidationIssue[] | null;
  /** `req_…` from the envelope, useful for backend logs. */
  readonly requestId: string | null;

  constructor(init: {
    status: number;
    code: string;
    message: string;
    details?: ValidationIssue[] | null;
    requestId?: string | null;
  }) {
    super(init.message);
    this.name = 'ApiError';
    this.status = init.status;
    this.code = init.code;
    this.details = init.details ?? null;
    this.requestId = init.requestId ?? null;
  }
}

/** The request never got an HTTP response: backend down, CORS, DNS, timeout. */
export class NetworkError extends Error {
  constructor(message = 'Не удалось подключиться к серверу. Попробуйте ещё раз позже.', options?: { cause?: unknown }) {
    super(message, options);
    this.name = 'NetworkError';
  }
}

export function isErrorResponse(value: unknown): value is ErrorResponse {
  if (typeof value !== 'object' || value === null) return false;
  const error = (value as { error?: unknown }).error;
  return (
    typeof error === 'object' &&
    error !== null &&
    typeof (error as { code?: unknown }).code === 'string' &&
    typeof (error as { message?: unknown }).message === 'string'
  );
}

const FALLBACK_MESSAGES: Record<number, string> = {
  400: 'Некорректный запрос',
  401: 'Не определён пользовательский контекст',
  403: 'Доступ запрещён',
  404: 'Ресурс не найден',
  409: 'Конфликт состояния',
  422: 'Некорректные входные данные',
  429: 'Превышен лимит запросов',
  500: 'Внутренняя ошибка сервера',
  502: 'Ошибка внешнего сервиса',
  503: 'Сервис временно недоступен',
};

export function apiErrorFromResponse(status: number, body: unknown): ApiError {
  if (isErrorResponse(body)) {
    return new ApiError({
      status,
      code: body.error.code,
      message: body.error.message,
      details: body.error.details ?? null,
      requestId: typeof body.request_id === 'string' ? body.request_id : null,
    });
  }
  return new ApiError({
    status,
    code: `http_${status}`,
    message: FALLBACK_MESSAGES[status] ?? 'Не удалось выполнить запрос',
  });
}

/** Text that is safe to show to the user for any thrown value. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError || error instanceof NetworkError) return error.message;
  return 'Непредвиденная ошибка интерфейса';
}
