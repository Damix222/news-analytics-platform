"""Deterministic self-check of a finished insight (no LLM, no I/O).

The orchestration already refuses foreign identities and unverified bank
evidence. This module adds the *epistemic* review of the produced answer:

1. every substantial claim is anchored to a source the run actually consumed;
   a `bank:` ref is only accepted for a `reviewed` evidence record and an
   `unknown` review status counts as unconfirmed;
2. unverified numbers are dropped from substantiated text instead of being
   published (`payment_fact` / `bank_analysis` texts are verbatim quotes and
   stay untouched);
3. a payment edge is never upgraded to damage or a causal link: in items that
   lean on a `payment_fact` every sentence asserting damage, causality or
   proof is removed and replaced by an "observation, not proof" notice, and
   the item stays `hypothesis`;
4. a model conclusion is never presented as the bank's position: bank
   prose that claims the bank's stance without reviewed grounds is removed;
5. whatever had to be removed is written into `limitations`, so the user sees
   what could not be confirmed rather than a silently shortened answer.

The function mutates and returns the same `BusinessInsight` instance and checks
that the result still passes `BusinessInsight` validation (`check_provenance`);
an item that lost every claim is removed instead of being left without grounds.
"""

import re

from pydantic import ValidationError

from app.contracts import BusinessInsight, Claim

# Kinds whose `text` is a verbatim quote of a stored record: masking numbers
# there would misrepresent the source, so they are re-checked only against data.
VERBATIM_KINDS = {"payment_fact", "bank_analysis", "news_fact", "company_fact"}

_DIGIT = re.compile(r"\d")

# Negative findings keep their numbers ("ущерб не рассчитан"), forecasts do not.
_NEGATED_NUMBER = re.compile(
    r"(?:\bне\b|\bбез\b|\bнедостаточно\b|\bотсутству\w*\b)[^.!?;]{0,40}$",
    re.IGNORECASE,
)
_MAX_QUANTIFIER_CHARS = 24
_UNIT_PREFIXES = (" %", " процент", " руб", " млн", " млрд", " тыс", " п.п")
# Neutral marker: it contains no digits and does not read as a value.
_MASK = "неподтверждённое значение"
_SPACE_BEFORE_PUNCT = re.compile(r" ([,.;:!?])")

# A model must not speak for the bank.
_BANK_VOICE = ("банк считает", "банк полагает", "позиция банка", "по мнению банка",
               "банк рекомендует", "банк прогнозирует", "банк ожидает", "банк гарантирует")
# Saying "the bank's position is not confirmed" is honest; asserting it is not.
_POSITION_UNKNOWN_BEFORE = re.compile(
    r'(?:\bне|\bнет|\bнеподтвержденная|\bнеизвестная|\bотсутствует|'
    r'\bне\s+(?:подтверждена|найдена))\s+$', re.I)
_POSITION_UNKNOWN_AFTER = re.compile(
    r'^\s*(?:(?:пока|еще)\s+)?'
    r'(?:по\s+(?:(?:этому|данному)\s+)?событию\s+)?'
    r'(?:(?:пока|еще)\s+)?'
    r'(?:не\s+(?:подтверждена|найдена|известна)|неизвестна|отсутствует)\b', re.I)

DAMAGE_TERMS = ("ущерб", "убыт", "потер", "разорен", "обязательно приведет",
                "неминуемо")
CAUSAL_TERMS = ("доказывает причин", "потому что", "вследствие этого платеж",
                "в результате этого платежа", "причиной ущерба",
                "является причиной", "вызвал ущерб", "подтверждает причин")

# Proof wording of any kind next to a payment edge is unproven by definition.
PROOF_TERMS = ("доказыва", "доказан", "подтверждает ущерб", "подтверждает убыт")
PAYMENT_NOTICE = ("Наблюдаемая платёжная связь не доказывает ущерб и не "
                  "подтверждает причинно-следственную связь.")
_SENTENCE = re.compile(r"[^.!?…]+(?:[.!?…]+|$)")


def _claims_damage(sentence: str) -> bool:
    """True when a sentence asserts damage, causality or proof."""
    lowered = sentence.lower()
    return any(term in lowered for term in DAMAGE_TERMS + CAUSAL_TERMS + PROOF_TERMS)


# Live tools attach payment grounds to AI-hypothesis refs, not only to the
# visible item's direct payment_fact claim IDs. Reject affirmative proof in
# that generated claim; keep cautious hypotheses and explicit negations.
_PAYMENT_PROOF = re.compile(
    r'\b(?:доказыва\w*|доказан(?:о|а|ы)?|'
    r'подтверждает\s+(?:ущерб|убыт\w*|причин\w*)|'
    r'(?:является\s+)?причиной\s+ущерба|вызва\w*\s+ущерб)\b', re.I)
_NEGATED_PAYMENT_PROOF = re.compile(r'\bне\s+$', re.I)


def _asserts_payment_proof(text: str) -> bool:
    # Check each occurrence: a negation elsewhere must not excuse an assertion.
    return any(not _NEGATED_PAYMENT_PROOF.search(text[:match.start()])
               for match in _PAYMENT_PROOF.finditer(text))


# A generated categorical loss forecast is unsupported even without graph data.
_CATEGORICAL_LOSS = re.compile(
    r'\b(?:(?:понес(?:ет|ут|ем|ете)|потеря(?:ет|ют|ем|ете))\s+'
    r'(?:убыт\w*|деньги|прибыл\w*|выручк\w*)|'
    r'(?:приведет|приведут|обернется|обернутся)\s+к\s+(?:убыт\w*|потер\w*|ущерб\w*))', re.I)
# A guarantee word is a certainty marker of its own: an earlier modal verb
# ("может ... и гарантированно потеряет") does not soften it.
_GUARANTEED = re.compile(r'\b(?:неизбежн\w*|неминуем\w*|гарантирова\w*)', re.I)
# A forecast verb in the indicative ("понесёт") is softened only by a
# condition of its clause or by a hedge of its own predicate. A modal verb
# ("может столкнуться ... и понесёт") governs infinitives, not this verb, and
# an adverb before an earlier "и" belongs to that other predicate.
_CONDITION = re.compile(r'\b(?:если|при\s+условии)\b', re.I)
_HEDGE = re.compile(
    r'\b(?:возможно|вероятно|предположительно|не\s+исключено)\b', re.I)
_PREDICATE_BREAK = re.compile(r'\bи\b')
_NOT_PROVEN = re.compile(
    r'\b(?:нет\s+(?:доказательств|подтверждений)|'
    r'не\s+(?:доказано|подтверждено|установлено))\s*,?\s*что\b', re.I)
# "не" right before the match, or "не может" ("Банк не может гарантировать").
_NEGATED = re.compile(r'\bне\s+(?:(?:может|могут|сможет|смогут)\s+)?$')
# A hedge covers only its own clause: a sentence end, a contrast or ", а".
_CLAUSE_BREAK = re.compile(r'[.!?;\n]|,\s*а\b|\b(?:но|однако|зато)\b')


def _asserts_categorical_loss(text: str) -> bool:
    lowered = text.lower().replace('ё', 'е')
    for pattern, hedges in ((_CATEGORICAL_LOSS, True), (_GUARANTEED, False)):
        for match in pattern.finditer(lowered):
            before = _CLAUSE_BREAK.split(lowered[:match.start()])[-1]
            if _NEGATED.search(before) or _NOT_PROVEN.search(before):
                continue
            if hedges and (_CONDITION.search(before)
                           or _HEDGE.search(_PREDICATE_BREAK.split(before)[-1])):
                continue
            return True
    return False


PURPOSE_BY_ROLE = {
    "cfo": "Оценка финансового эффекта для роли CFO",
    "ceo": "Оценка управленческих последствий для роли CEO",
}


def _number_fragments(text: str) -> list[tuple[str, str]]:
    """Bounded `(quantifier, span)` pairs around every digit, or [].

    A trailing unit/percent token and the leading quantifier word are part of
    the span, so `около 30 процентов` is removed as a whole, not digit by digit.
    """
    fragments: list[tuple[str, str]] = []
    for match in _DIGIT.finditer(text):
        begin, end = match.start(), match.end()
        while begin > 0 and not text[begin - 1].isspace():
            begin -= 1
        while end < len(text) and not text[end].isspace():
            end += 1
        # Take whole unit words (`12 млн рублей`): `5000000 рублей` must not
        # leave `лей` behind. Punctuation after a unit stays in the sentence.
        while text[end:].lower().startswith(_UNIT_PREFIXES):
            unit_end = end + 1
            while unit_end < len(text) and not text[unit_end].isspace():
                unit_end += 1
            word = text[end:unit_end]
            unit = word.rstrip(",;:!?)")
            rest = text[unit_end:].lstrip()
            if unit.endswith(".") and (unit != word or not rest or rest[0].isupper()):
                unit = unit[:-1]  # A sentence end, not an abbreviation (`руб.`).
            end += len(unit)
            if unit != word:
                break
        quantifier = text[max(0, begin - _MAX_QUANTIFIER_CHARS):begin]
        fragments.append((quantifier, text[begin:end]))
    return fragments


def _unverified_number(text: str) -> bool:
    """True when a digit carries a non-negated, unbacked quantitative claim."""
    return any(
        not _NEGATED_NUMBER.search(quantifier)
        for quantifier, _span in _number_fragments(text)
    )


def _mask_numbers(text: str) -> str:
    """Remove unbacked numbers (and their %/unit) from a draft sentence."""
    masked = text
    for _quantifier, span in sorted(_number_fragments(text), key=lambda f: -len(f[1])):
        masked = masked.replace(span, f" {_MASK} ", 1)
    return _SPACE_BEFORE_PUNCT.sub(r"\1", " ".join(masked.split()))


# The bank (or "Альфа-Банк") as the subject ("банк", "банки", "банком") of a
# guarantee or promise, not "ставки банка ... компания обещает", up to twelve
# words apart in one clause ("банк по нашим оценкам почти наверняка гарантирует"): no sentence
# end, contrast or subordinate clause ("а", "что", ...) in between. Only a "не"
# of the verb itself negates it ("не гарантирует", "не может гарантировать"),
# not one of another word ("банк, не раздумывая, гарантирует").
_BANK_GUARANTEE = re.compile(
    r'\bбанк(?:и|ом|ами)?\b((?:[ ,]+[а-я-]+){0,12}?)[ ,]+'
    r'(?P<verb>гарантир\w*|обеща\w*|да\w* гаранти\w*)')
_BANK_GUARANTEE_NEGATED = re.compile(
    r'\bне\s+(?:(?:может|могут|сможет|смогут|всегда|обязательно|вправе)\s+){0,2}$')
_GUARANTEE_GAP_BREAK = re.compile(
    r'\b(?:а|но|однако|зато|что|чтобы|котор\w*|если)\b')
# "Гарантия банка" as a claim; "гарантии банка нет", "без гарантии банка" negate it.
_BANK_GUARANTEE_NOUN = re.compile(r'\bгаранти\w* (?:альфа-)?банка\b')
_NOUN_NEGATED_BEFORE = re.compile(r'\b(?:нет|без|не)\s+$')
_NOUN_NEGATED_AFTER = re.compile(
    r' (?:нет|отсутству\w*|неизвестн\w*|не (?:подтвержден\w*|найден\w*|известн\w*))\b')


def _has_bank_voice(text: str) -> bool:
    """Attribute uncertainty to the bank-position phrase, not an unrelated 'не'."""
    lowered = " ".join(text.lower().replace('ё', 'е').replace('\u2011', '-').split())
    for match in _BANK_GUARANTEE.finditer(lowered):
        if _GUARANTEE_GAP_BREAK.search(match.group(1) or ''):
            continue
        if not _BANK_GUARANTEE_NEGATED.search(lowered[:match.start('verb')]):
            return True
    for match in _BANK_GUARANTEE_NOUN.finditer(lowered):
        before = re.split(r'[.!?;:\n]', lowered[:match.start()])[-1]
        if not (_NOUN_NEGATED_BEFORE.search(before)
                or _NOUN_NEGATED_AFTER.match(lowered, match.end())):
            return True
    for phrase in _BANK_VOICE:
        position = lowered.find(phrase)
        while position != -1:
            end = position + len(phrase)
            before = re.split(r'[.!?;,:\n]', lowered[:position])[-1]
            after = lowered[end:]
            unknown_position = phrase == 'позиция банка' and (
                _POSITION_UNKNOWN_BEFORE.search(before)
                or _POSITION_UNKNOWN_AFTER.match(after))
            if not unknown_position:
                return True
            position = lowered.find(phrase, end)
    return False


def _unconfirmed_bank_refs(claim: Claim, reviewed_evidence: frozenset[str]) -> list[str]:
    return [
        ref for ref in claim.source_refs
        if ref.startswith("bank:") and ref.removeprefix("bank:") not in reviewed_evidence
    ]


def _drop_claim(result: BusinessInsight, claim: Claim) -> None:
    """Remove one claim and close the provenance of every item that used it."""
    result.claims = [item for item in result.claims if item.claim_id != claim.claim_id]
    _reconcile_items(result)
    position = result.bank_position
    if position.status == "supported" and claim.claim_id in position.claim_ids:
        result.bank_position = position.model_copy(update={
            "status": "not_found", "summary": None, "claim_ids": [], "evidence_ids": [],
        })
    _add_limitation(
        result,
        "Формулировки без подтверждённых источников заменены пометкой о снятии",
    )


def _add_limitation(result: BusinessInsight, text: str) -> None:
    if text not in result.limitations:
        result.limitations.append(text)


# Deterministic template sentences produced by `builder.build_insight`. They
# only state what is *not* known, so they stay honest without any claim behind
# them; anything else that loses its last claim must be replaced by a notice.
TEMPLATE_SENTENCES = (
    "Возможны изменения в условиях работы компании",
    "Проверить применимость события к собственным условиям",
    "Возможности для компании по имеющимся данным не выделены",
)
UNGROUNDED_PLACEHOLDER = (
    "Вывод снят при самопроверке: источников для него недостаточно"
)


def _ground_item(result: BusinessInsight, linked) -> bool:
    """Close the provenance of one item; False when it has no grounds left.

    Unknown claim ids are dropped and `source_refs` is rebuilt as the union of
    the surviving claims, as `check_provenance` requires. An item that loses
    every claim cannot stay: `EvidenceLinkedItem` needs at least one claim and
    one source. `event_summary` is a news fact and fails the review; the
    mandatory `why_relevant` becomes a notice anchored to the event itself;
    list items are reported back so the caller removes them.
    """
    by_id = {claim.claim_id: claim for claim in result.claims}
    lost = [cid for cid in linked.claim_ids if cid not in by_id]
    linked.claim_ids = [cid for cid in linked.claim_ids if cid in by_id]
    linked.source_refs = sorted({
        ref for cid in linked.claim_ids for ref in by_id[cid].source_refs
    })
    if linked.claim_ids:
        if lost and not linked.text.strip().startswith(TEMPLATE_SENTENCES):
            # A sentence written on a removed ground no longer says what the
            # remaining claims support: show the notice instead of the claim.
            linked.text = UNGROUNDED_PLACEHOLDER
            linked.epistemic_status = "hypothesis"
        return True
    if linked is result.event_summary:
        raise ValueError("Review left the event summary without claims")
    if linked is result.why_relevant:
        if not result.event_summary.claim_ids:
            raise ValueError("Review left the event summary without claims")
        linked.claim_ids = list(result.event_summary.claim_ids)
        linked.source_refs = list(result.event_summary.source_refs)
        linked.text = UNGROUNDED_PLACEHOLDER
        linked.epistemic_status = "hypothesis"
        return True
    return False


def _reconcile_items(result: BusinessInsight) -> None:
    """Re-close every item after claims changed; drop items left ungrounded."""
    _ground_item(result, result.event_summary)
    _ground_item(result, result.why_relevant)
    removed = False
    for field in ("risks", "opportunities", "possible_actions"):
        kept = [item for item in getattr(result, field) if _ground_item(result, item)]
        removed |= len(kept) != len(getattr(result, field))
        setattr(result, field, kept)
    highlights = [h for h in result.graph_highlights if _ground_item(result, h.explanation)]
    removed |= len(highlights) != len(result.graph_highlights)
    result.graph_highlights = highlights
    if removed:
        _add_limitation(
            result,
            "Выводы, у которых не осталось подтверждённых оснований, удалены",
        )


def _ensure_grounded(result: BusinessInsight) -> None:
    """Fail closed instead of publishing a fact sentence without any claim."""
    if not result.claims:
        raise ValueError("Review removed every claim: analysis has no grounds")
    _reconcile_items(result)


def review_insight(
    result: BusinessInsight, *, reviewed_evidence: frozenset[str] | set[str] = frozenset()
) -> BusinessInsight:
    """Apply the self-check to `result` in place and return it.

    Args:
        result: a contract-valid insight produced by the builder/orchestrator.
        reviewed_evidence: ids the run actually verified as `reviewed` bank
            evidence. Any other `bank:` ref makes its claim unconfirmed.

    The review never adds claims, sources or numeric precision; it can only
    remove or qualify what the run could not substantiate.

    Raises:
        ValueError: the review would leave the insight without grounds, which
            the caller must treat as a failed analysis rather than publish.
    """
    reviewed = frozenset(reviewed_evidence)
    # 1. Source anchoring, bank voice and unverified numbers.
    for claim in list(result.claims):
        if _unconfirmed_bank_refs(claim, reviewed):
            _drop_claim(result, claim)
            _add_limitation(
                result,
                "Вывод снят: источник не подтверждён проверкой (нет статуса reviewed)",
            )
            continue
        if claim.kind == "ai_hypothesis" and _has_bank_voice(claim.text):
            _drop_claim(result, claim)
            _add_limitation(
                result,
                "Формулировка модели как позиции банка удалена: подтверждённого "
                "мнения банка по событию нет",
            )
            continue
        if (claim.kind == "ai_hypothesis"
                and any(ref.startswith("payment:") for ref in claim.source_refs)
                and _asserts_payment_proof(claim.text)):
            _drop_claim(result, claim)
            _add_limitation(
                result,
                "Гипотеза снята: наблюдаемый платёж не доказывает поставку, "
                "зависимость, ущерб или причинную связь",
            )
            continue
        if claim.kind == "ai_hypothesis" and _asserts_categorical_loss(claim.text):
            _drop_claim(result, claim)
            _add_limitation(result, "Категоричный прогноз убытков снят: подтверждённых оснований нет")
            continue
        if claim.kind in VERBATIM_KINDS or not _unverified_number(claim.text):
            continue
        # A quote keeps its numbers; a generated sentence loses them.
        claim.text = _mask_numbers(claim.text)
        claim.uncertainty = (
            "Числовые величины из ответа модели удалены: подтверждённых "
            "данных для них нет"
        )
        _add_limitation(
            result,
            "Числовые оценки модели не опубликованы: источников для них нет",
        )

    # Items that lost their grounds are closed or removed before the checks
    # below, so only statements that will be published are inspected.
    _reconcile_items(result)
    for linked in [result.why_relevant, *result.risks,
                   *result.opportunities, *result.possible_actions]:
        if _has_bank_voice(linked.text):
            # The visible sentence itself claims a bank stance; a supporting
            # fact claim elsewhere in the list does not make it the bank's view.
            linked.text = UNGROUNDED_PLACEHOLDER
            linked.epistemic_status = "hypothesis"
            _add_limitation(
                result,
                "Формулировка как позиция банка заменена: подтверждённого "
                "мнения банка по событию нет",
            )
        if _unverified_number(linked.text):
            linked.text = _mask_numbers(linked.text)
            _add_limitation(
                result,
                "Числовые оценки модели не опубликованы: источников для них нет",
            )

    # 2. A payment observation is never damage or a causal proof.
    by_id = {claim.claim_id: claim for claim in result.claims}
    for linked in [*result.risks, *result.opportunities, *result.possible_actions]:
        claims = [by_id[cid] for cid in linked.claim_ids if cid in by_id]
        if not any(claim.kind == "payment_fact" for claim in claims):
            continue
        sentences = _SENTENCE.findall(linked.text)
        kept = [sentence for sentence in sentences if not _claims_damage(sentence)]
        if len(kept) == len(sentences):
            continue
        # The unproven sentence is removed, not followed by a rebuttal: a
        # negation elsewhere in the text does not cancel a positive claim.
        linked.epistemic_status = "hypothesis"
        linked.text = " ".join([*(s.strip() for s in kept if s.strip()), PAYMENT_NOTICE])
        _add_limitation(
            result,
            "Платёжная связь показана как наблюдение, а не как доказательство "
            "ущерба или причины",
        )

    # 3. Nothing may be left uninspectable or silently dropped.
    _ensure_grounded(result)
    if result.bank_position.status == "supported" and not reviewed_evidence:
        raise ValueError("Supported bank position without reviewed evidence")

    # 4. The user must know that part of the answer is still a hypothesis.
    for line in (PURPOSE_BY_ROLE.get(result.role, "Роль участника не определена"),
                 "Отдельные выводы остаются гипотезами и помечены как неподтверждённые"):
        _add_limitation(result, line)

    # 5. The reviewed insight must still satisfy the public contract. The
    #    Pydantic error is not passed on: it may quote the model's text.
    try:
        BusinessInsight.model_validate(result.model_dump(mode="json"))
    except ValidationError:
        raise ValueError("Review left the insight without valid provenance") from None
    return result
