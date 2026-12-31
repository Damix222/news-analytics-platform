import { PRODUCT_FLAG_LABELS, clientTypeLabel, dataQualityWarningText } from '../api/dictionaries';
import type { CompanyProfile, ProductFlag } from '../api/types';
import { formatRub } from '../format';
import { CompanyAvatar } from './CompanyAvatar';

/** Profile facts from the catalog. Missing values are shown as unknown, never guessed. */
export function CompanyHeader({ company }: { company: CompanyProfile }) {
  const products = (Object.keys(PRODUCT_FLAG_LABELS) as ProductFlag[])
    .filter((flag) => company.product_flags[flag] === true)
    .map((flag) => PRODUCT_FLAG_LABELS[flag]);
  const place = [company.city, company.region].filter(Boolean).join(', ');

  return (
    <header className="company-header">
      <div className="company-header__title">
        <CompanyAvatar name={company.display_name} id={company.company_id} size="lg" />
        <h1 className="page__title">{company.display_name}</h1>
      </div>
      <div className="badges">
        {company.client_type && <span className="badge">{clientTypeLabel(company.client_type)}</span>}
        {/* Legacy v0.2 flag from the company's own revenue, not the group criterion; without revenue it is unsupported. */}
        {company.is_large_business === true && company.revenue_amount !== null && (
          <span className="badge">выручка компании &gt;15 млрд ₽</span>
        )}
      </div>
      <dl className="facts">
        <div>
          <dt>Деятельность</dt>
          <dd>
            {company.okved_name ?? 'не указана'}
            {company.okved_code && ` (ОКВЭД ${company.okved_code})`}
          </dd>
        </div>
        <div>
          <dt>Регион</dt>
          <dd>{place || 'не указан'}</dd>
        </div>
        <div>
          <dt>Выручка компании за 2025 год</dt>
          <dd>{company.revenue_amount ? formatRub(company.revenue_amount) : 'нет данных'}</dd>
        </div>
        <div>
          <dt>Продукты банка</dt>
          <dd>{products.length ? products.join(', ') : 'нет данных'}</dd>
        </div>
        {(company.fts_country_name || company.fts_flag === true) && (
          <div>
            <dt>Страна в данных ФТС</dt>
            <dd>{company.fts_country_name ?? 'не указана'}</dd>
          </div>
        )}
      </dl>
      {!company.data_quality.profile_complete && (
        <details className="profile-note">
          <summary>
            <strong>Профиль неполный.</strong> Выводы по компании могут быть ограничены.
            {company.data_quality.warnings.length > 0 && <span className="profile-note__more">Чего не хватает</span>}
          </summary>
          {company.data_quality.warnings.length > 0 && (
            <ul>
              {company.data_quality.warnings.map((w) => (
                <li key={w}>{dataQualityWarningText(w)}</li>
              ))}
            </ul>
          )}
        </details>
      )}
    </header>
  );
}
