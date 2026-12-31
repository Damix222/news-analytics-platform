from typing import Literal

from app.contracts.common import CalendarDate, NonNegativeInt, PositiveInt, PublicDTO


class BankEvidence(PublicDTO):
    evidence_id: str
    document_id: str
    document_title: str
    document_date: CalendarDate | None
    page_number: PositiveInt
    chunk_index: NonNegativeInt
    text: str
    extraction_method: Literal["ocr", "text_layer"]
    review_status: Literal["unreviewed", "reviewed", "rejected"]
    source_kind: Literal["bank_pdf"]
