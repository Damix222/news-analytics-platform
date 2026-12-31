"""Frozen initial dictionaries for ranker_v1. Changes require version review."""

import re
import unicodedata
from types import MappingProxyType

MAPPING_VERSION = 'ranker_v1'
TOPIC_PATTERNS = MappingProxyType({
    'interest_rates': r'ключев\w* ставк|процентн\w* ставк|interest rates?',
    'credit_conditions': r'кредитован|услови\w* кредит|credit conditions?',
    'liquidity': r'ликвидност|liquidity',
    'strategy': r'стратеги|strateg(?:y|ic)',
    'sector_outlook': r'отраслев\w* прогноз|прогноз\w* отрасл|sector outlook',
    'regulation': r'регулирован|лицензи|санкци|манипулирован|regulat|sanctions?',
    'transport': r'грузоперевоз|железнодорож|транспорт|transport|freight',
    'construction': r'строительств|construction',
    'retail': r'розничн\w* торгов|retail',
})
TOPIC_OKVED = MappingProxyType({
    'transport': ('49', '50', '51'),
    'construction': ('41', '42', '43'),
    'retail': ('47',),
})
# No regional dictionary or article entity linker has been approved/supplied.
# No region/counterparty points are inferred from unstructured news text.


def normalize_text(text):
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split())


def extract_topics(text):
    text = normalize_text(text)
    return sorted(topic for topic, pattern in TOPIC_PATTERNS.items()
                  if re.search(pattern, text))
