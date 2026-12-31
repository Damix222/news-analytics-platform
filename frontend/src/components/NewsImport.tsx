import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { ApiError, api } from '../api';
import type { NewsItem } from '../api/types';
import { config } from '../config';
import { describeError } from './States';

/**
 * The backend accepts only these sites: `ARTICLE_HOSTS` in
 * backend/app/modules/news/url_import.py. Update the hint together with it.
 */
export const IMPORT_SOURCES_HINT = 'Сейчас поддерживаются статьи с сайта Банка России (cbr.ru)';

type ImportState =
  | { status: 'idle' }
  | { status: 'invalid'; message: string }
  | { status: 'loading' }
  | { status: 'done'; item: NewsItem; created: boolean }
  | { status: 'error'; error: unknown };

/** Texts for POST /news/import; other statuses fall back to describeError. */
export function describeImportError(error: unknown): { title: string; hint: string } {
  if (error instanceof ApiError) {
    switch (error.status) {
      case 403:
        // The backend answers the same plain 403 for a foreign site and for the
        // synthetic demo mode, so the text names both causes.
        return {
          title: 'Этот источник пока не поддерживается',
          hint: `Сервер не принял ссылку. ${IMPORT_SOURCES_HINT}. В демо-режиме с синтетическими данными загрузка отключена.`,
        };
      case 422:
        return { title: 'Проверьте ссылку', hint: 'Сервер не смог разобрать адрес. Нужна полная ссылка на статью.' };
      case 502:
        return {
          title: 'Не удалось получить статью с сайта источника',
          hint:
            config.mode === 'fixtures'
              ? error.message
              : 'Сайт не ответил или на странице не нашлось текста статьи. Попробуйте позже или другую ссылку.',
        };
    }
  }
  return describeError(error);
}

function validate(url: string): string | null {
  if (!url) return 'Вставьте ссылку на статью';
  if (!/^https:\/\//i.test(url)) return 'Ссылка должна начинаться с https://';
  return null;
}

/** Case criterion 5: the user brings an article by URL and analyses it for the company. */
export function NewsImport({ companyId, onImported }: { companyId: string; onImported: () => void }) {
  const [url, setUrl] = useState('');
  const [state, setState] = useState<ImportState>({ status: 'idle' });
  // A ref, not state: two clicks in one tick must not send two requests.
  const inFlight = useRef<AbortController | null>(null);

  useEffect(() => () => inFlight.current?.abort(), []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (inFlight.current) return;
    const value = url.trim();
    const invalid = validate(value);
    if (invalid) {
      setState({ status: 'invalid', message: invalid });
      return;
    }
    const controller = new AbortController();
    inFlight.current = controller;
    setState({ status: 'loading' });
    try {
      const { item, created } = await api.importNews({ url: value }, controller.signal);
      if (controller.signal.aborted) return;
      setState({ status: 'done', item, created });
      setUrl('');
      onImported();
    } catch (error) {
      if (!controller.signal.aborted) setState({ status: 'error', error });
    } finally {
      inFlight.current = null;
    }
  }

  const loading = state.status === 'loading';
  const newsUrl =
    state.status === 'done'
      ? `/companies/${encodeURIComponent(companyId)}/news/${encodeURIComponent(state.item.news_id)}`
      : '';

  return (
    <form className="panel news-import" onSubmit={submit} noValidate aria-labelledby="news-import-title">
      <h3 id="news-import-title" className="news-import__title">
        Проанализировать свою новость
      </h3>
      <p className="news-import__hint">
        {IMPORT_SOURCES_HINT}.
        {config.mode === 'fixtures' && ' Синтетический режим: статьи из интернета не загружаются.'}
      </p>
      <div className="news-import__row">
        <input
          type="url"
          inputMode="url"
          className="news-import__input"
          placeholder="https://www.cbr.ru/press/…"
          aria-label="Ссылка на статью"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          disabled={loading}
          aria-invalid={state.status === 'invalid'}
        />
        <button type="submit" className="button button--primary" disabled={loading}>
          {loading ? 'Загружаем…' : 'Загрузить'}
        </button>
      </div>
      {state.status === 'invalid' && (
        <p className="news-import__message news-import__message--error" role="alert">
          {state.message}
        </p>
      )}
      {state.status === 'error' && <ImportError error={state.error} />}
      {state.status === 'done' && (
        <div className="news-import__message" role="status">
          <p className="news-import__result">
            <strong>{state.created ? 'Новость загружена' : 'Эта новость уже была загружена'}:</strong>{' '}
            {state.item.title}
          </p>
          <p className="news-import__meta">
            Лента обновлена. Новость появится в ней, если подходит компании по ранжированию.
          </p>
          <Link to={newsUrl} className="news-card__action">
            Открыть и проанализировать →
          </Link>
        </div>
      )}
    </form>
  );
}

function ImportError({ error }: { error: unknown }) {
  const { title, hint } = describeImportError(error);
  return (
    <div className="news-import__message news-import__message--error" role="alert">
      <p className="news-import__result">
        <strong>{title}</strong>
      </p>
      <p className="news-import__meta">{hint}</p>
    </div>
  );
}
