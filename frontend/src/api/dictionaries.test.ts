import { describe, expect, it } from 'vitest';
import {
  CSV_FIELD_LABELS,
  TOPIC_LABELS,
  clientTypeLabel,
  dataQualityWarningText,
  parseSourceRef,
  topicLabel,
} from './dictionaries';

describe('dictionaries', () => {
  it('has labels for all 24 CSV fields of df_Uid_data_hack.csv', () => {
    expect(Object.keys(CSV_FIELD_LABELS)).toHaveLength(24);
  });

  it('labels all 9 ranker_v1 topics and hides unknown codes', () => {
    expect(Object.keys(TOPIC_LABELS).sort()).toEqual([
      'construction',
      'credit_conditions',
      'interest_rates',
      'liquidity',
      'regulation',
      'retail',
      'sector_outlook',
      'strategy',
      'transport',
    ]);
    expect(topicLabel('interest_rates')).toBe('Процентные ставки');
    expect(topicLabel('new_topic')).toBe('Другая тема');
  });

  it('labels CLOSE_CLIENT as a former client', () => {
    expect(clientTypeLabel('CLOSE_CLIENT')).toBe('бывший клиент');
    expect(clientTypeLabel('CLIENT')).toBe('клиент банка');
  });

  it('parses source refs', () => {
    expect(parseSourceRef('news:news_demo_001')).toEqual({ kind: 'news', newsId: 'news_demo_001' });
    expect(parseSourceRef('company:U_10101:CL_PRODUCT_LOA_MARK')).toEqual({
      kind: 'company',
      companyId: 'U_10101',
      field: 'CL_PRODUCT_LOA_MARK',
    });
    expect(parseSourceRef('company:U_10101')).toEqual({ kind: 'company', companyId: 'U_10101', field: null });
    expect(parseSourceRef('payment:edge_1')).toEqual({ kind: 'payment', edgeId: 'edge_1' });
    expect(parseSourceRef('bank:ev_1')).toEqual({ kind: 'bank', evidenceId: 'ev_1' });
    expect(parseSourceRef('weird')).toEqual({ kind: 'unknown', raw: 'weird' });
  });

  it('names the CSV column in data-quality warnings', () => {
    expect(dataQualityWarningText('AMOUNT_WORKERS_SPARK_GRADATION: значение отсутствует')).toBe(
      'Численность (СПАРК): значение отсутствует',
    );
    expect(dataQualityWarningText('AMOUNT_WORKERS_SPARK_GRADATION отсутствует')).toBe('Численность (СПАРК) отсутствует');
    // Unknown columns and free text are left untouched.
    expect(dataQualityWarningText('NEW_FIELD: значение отсутствует')).toBe('NEW_FIELD: значение отсутствует');
    expect(dataQualityWarningText('Все сведения синтетические')).toBe('Все сведения синтетические');
    expect(dataQualityWarningText('is_large_business=true — тестовый флаг')).toBe('is_large_business=true — тестовый флаг');
  });
});
