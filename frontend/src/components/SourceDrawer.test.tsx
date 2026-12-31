import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import bankEvidence from '../../../data/fixtures/contracts/v0.2/bank-evidence-unreviewed.json';
import companyFull from '../../../data/fixtures/contracts/v0.2/company-full.json';
import newsFixture from '../../../data/fixtures/contracts/v0.2/news.json';
import newsUndated from '../../../data/fixtures/contracts/v0.2/news-undated.json';
import { api } from '../api';
import { ApiError } from '../api/errors';
import type { BankEvidence, CompanyProfile, NewsItem } from '../api/types';
import { BankEvidenceDetails, SourceDrawerProvider, SourceRefChip, companyFieldValue } from './SourceDrawer';

const company = companyFull as CompanyProfile;
const news = newsFixture as NewsItem;
const evidence = bankEvidence as BankEvidence;

function renderChip(sourceRef: string) {
  return render(
    <SourceDrawerProvider company={company} news={[news]}>
      <SourceRefChip sourceRef={sourceRef} />
    </SourceDrawerProvider>,
  );
}

function openChip(name: string | RegExp) {
  const chip = screen.getByRole('button', { name });
  chip.focus();
  fireEvent.click(chip);
  return screen.getByRole('dialog');
}

const bodyText = () => document.body.textContent ?? '';

afterEach(() => vi.restoreAllMocks());

describe('source drawer', () => {
  it('opens a loaded article without a request', () => {
    const getNews = vi.spyOn(api, 'getNews');
    renderChip('news:news_demo_001');
    const dialog = openChip('Новость');

    expect(within(dialog).getByRole('heading', { name: 'Новость' })).toBeInTheDocument();
    expect(within(dialog).getByText(news.title)).toBeInTheDocument();
    expect(within(dialog).getByText(news.source_name!)).toBeInTheDocument();
    expect(within(dialog).getByRole('link', { name: /первоисточник/ })).toHaveAttribute('href', news.source_url);
    expect(getNews).not.toHaveBeenCalled();
  });

  it('fetches another article and shows an unknown date', async () => {
    const other = newsUndated as NewsItem;
    const getNews = vi.spyOn(api, 'getNews').mockResolvedValue(other);
    renderChip(`news:${other.news_id}`);
    const dialog = openChip('Другая новость');

    expect(await within(dialog).findByText(other.title)).toBeInTheDocument();
    expect(within(dialog).getByText('дата неизвестна')).toBeInTheDocument();
    expect(getNews).toHaveBeenCalledWith(other.news_id, expect.any(AbortSignal));
  });

  it('shows a readable error when the article is not found', async () => {
    vi.spyOn(api, 'getNews').mockRejectedValue(new ApiError({ status: 404, code: 'http_404', message: 'x' }));
    renderChip('news:news_missing');
    const dialog = openChip('Другая новость');
    expect(await within(dialog).findByText('Источник не найден')).toBeInTheDocument();
  });

  it('shows a company field label and the value from the loaded profile', () => {
    renderChip('company:U_DEMO_001:CL_PRODUCT_LOA_MARK');
    const dialog = openChip('Профиль компании: Кредитный продукт');

    expect(within(dialog).getByText(company.display_name)).toBeInTheDocument();
    expect(within(dialog).getByText('Кредитный продукт')).toBeInTheDocument();
    expect(within(dialog).getByText('да')).toBeInTheDocument();
    expect(bodyText()).not.toContain('CL_PRODUCT_LOA_MARK');
  });

  it('says a CSV field is not in the public DTO instead of inventing a value', () => {
    renderChip('company:U_DEMO_001:OKFS_NAME');
    const dialog = openChip('Профиль компании: Форма собственности');
    expect(
      within(dialog).getByText('Поле не передаётся в публичном DTO; значение неизвестно'),
    ).toBeInTheDocument();
  });

  it('maps CSV fields to DTO values', () => {
    expect(companyFieldValue(company, 'MAINOKVED_CODE')).toBe(company.okved_code);
    expect(companyFieldValue(company, 'CL_PRODUCT_GAR_MARK')).toBe('нет');
    expect(companyFieldValue({ ...company, city: null }, 'CITY')).toBeNull();
    expect(companyFieldValue(company, 'ECO_MARK_LABEL')).toBeUndefined();
  });

  it('describes a payment ref as an observed payment link without supply wording', () => {
    renderChip('payment:edge_demo_001');
    const dialog = openChip('Платёжная связь');

    expect(within(dialog).getByText('Наблюдаемая платёжная связь из выгрузки платежей.')).toBeInTheDocument();
    expect(within(dialog).getByText(/появятся вместе с графом связей/)).toBeInTheDocument();
    for (const word of ['постав', 'контракт', 'зависим']) expect(dialog.textContent).not.toMatch(new RegExp(word, 'i'));
  });

  it('loads bank evidence and warns that an unreviewed fragment is not a bank position', async () => {
    const get = vi.spyOn(api, 'getBankEvidence').mockResolvedValue(structuredClone(evidence));
    renderChip('bank:evidence_demo_001');
    const dialog = openChip('Материал банка');

    expect(await within(dialog).findByText(evidence.document_title)).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('evidence_demo_001', expect.any(AbortSignal));
    expect(within(dialog).getByRole('note')).toHaveTextContent('Фрагмент не проверен, не является позицией банка');
    expect(within(dialog).getByText('дата неизвестна')).toBeInTheDocument();
    expect(within(dialog).getByText('1')).toBeInTheDocument();
    // Unreviewed OCR is not quoted: only metadata and the warning remain.
    expect(dialog.textContent).not.toContain(evidence.text);
    expect(dialog.querySelector('blockquote')).toBeNull();
  });

  it('quotes the fragment text only when it is reviewed', async () => {
    vi.spyOn(api, 'getBankEvidence').mockResolvedValue({ ...structuredClone(evidence), review_status: 'reviewed' });
    renderChip('bank:evidence_demo_001');
    const dialog = openChip('Материал банка');
    expect(await within(dialog).findByText(evidence.text)).toBeInTheDocument();
    expect(within(dialog).getByText(/Текст фрагмента: распознан OCR/)).toBeInTheDocument();
  });

  it('hides rejected fragment text', async () => {
    vi.spyOn(api, 'getBankEvidence').mockResolvedValue({ ...structuredClone(evidence), review_status: 'rejected' });
    renderChip('bank:evidence_demo_001');
    const dialog = openChip('Материал банка');
    expect(await within(dialog).findByRole('note')).toHaveTextContent('отклонён при проверке');
    expect(dialog.textContent).not.toContain(evidence.text);
  });

  it('does not show bank evidence returned for another evidence_id', async () => {
    vi.spyOn(api, 'getBankEvidence').mockResolvedValue({
      ...structuredClone(evidence),
      evidence_id: 'evidence_other',
      review_status: 'reviewed',
    });
    renderChip('bank:evidence_demo_001');
    const dialog = openChip('Материал банка');
    expect(await within(dialog).findByText('Сервер вернул другой источник')).toBeInTheDocument();
    expect(dialog.textContent).not.toContain(evidence.document_title);
    expect(dialog.textContent).not.toContain(evidence.text);
  });

  it('does not show an article returned for another news_id', async () => {
    const other = newsUndated as NewsItem;
    vi.spyOn(api, 'getNews').mockResolvedValue(other);
    renderChip('news:news_requested');
    const dialog = openChip('Другая новость');
    expect(await within(dialog).findByText('Сервер вернул другой источник')).toBeInTheDocument();
    expect(dialog.textContent).not.toContain(other.title);
    expect(within(dialog).queryByRole('link')).not.toBeInTheDocument();
  });

  it('shows a readable error when bank evidence is not served yet', async () => {
    vi.spyOn(api, 'getBankEvidence').mockRejectedValue(new ApiError({ status: 404, code: 'http_404', message: 'x' }));
    renderChip('bank:evidence_demo_001');
    const dialog = openChip('Материал банка');
    expect(await within(dialog).findByText('Фрагмент материала не найден')).toBeInTheDocument();
  });

  it('marks material from an earlier year as historical', () => {
    render(
      <BankEvidenceDetails
        evidence={{ ...evidence, document_date: '2021-05-20', review_status: 'reviewed' }}
        now={new Date('2026-10-22T00:00:00Z')}
      />,
    );
    expect(screen.getByText('Исторический материал 2021 года (старше 12 месяцев), не текущая позиция банка.')).toBeInTheDocument();
    expect(screen.getByText('20 мая 2021 г.')).toBeInTheDocument();
    expect(screen.queryByText(/не является позицией банка/)).not.toBeInTheDocument();
  });

  it('does not mark material from the last 12 months as historical', () => {
    render(
      <BankEvidenceDetails
        evidence={{ ...evidence, document_date: '2025-12-01', review_status: 'reviewed' }}
        now={new Date('2026-10-22T00:00:00Z')}
      />,
    );
    expect(screen.queryByText(/Исторический материал/)).not.toBeInTheDocument();
  });

  it('closes on Escape and on the close button, returning focus to the chip', () => {
    renderChip('payment:edge_demo_001');
    const chip = screen.getByRole('button', { name: 'Платёжная связь' });

    let dialog = openChip('Платёжная связь');
    expect(within(dialog).getByRole('button', { name: 'Закрыть' })).toHaveFocus();
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(chip).toHaveFocus();

    dialog = openChip('Платёжная связь');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Закрыть' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('keeps Tab focus inside the panel', () => {
    renderChip('news:news_demo_001');
    const dialog = openChip('Новость');
    const close = within(dialog).getByRole('button', { name: 'Закрыть' });
    const link = within(dialog).getByRole('link');

    link.focus();
    fireEvent.keyDown(link, { key: 'Tab' });
    expect(close).toHaveFocus();
    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true });
    expect(link).toHaveFocus();
  });

  it('renders a plain chip without a provider', () => {
    render(<SourceRefChip sourceRef="payment:edge_demo_001" />);
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.getByText('Платёжная связь')).toBeInTheDocument();
  });
});
