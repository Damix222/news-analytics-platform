"""Read-only AnalysisTools-shaped bank interface; no agent/API registration."""
from contextlib import closing
import re

from app.contracts.bank import BankEvidence

from .offline import (OfflineBankSearch, _check, _date, _integer, _readonly,
                      content_checksum, document_id, evidence_id as make_evidence_id, _text,
                      keyword_matches)

KEYWORD_CANDIDATES=20  # MATCH already needs two prefixes; bm25 ranks, keyword_matches rechecks words.
SEARCH_RESULTS=5


class BankSearchAdapter:
    """Return valid public DTOs only; manual candidates remain internal.

    Stage 2A has no human-approval importer. A stored PASS is still unreviewed;
    full rebuild never carries approvals. Production review belongs to backend.
    """
    def __init__(self,path):
        self.search=OfflineBankSearch(path)

    def search_bank_analytics(self,query: str) -> list[dict]:
        hits,stems=self.search.search_keywords(query,public_methods_only=True,limit=KEYWORD_CANDIDATES)
        hits=[hit for hit in hits if keyword_matches(stems,hit['text'])][:SEARCH_RESULTS]
        result=[]
        for hit in hits:
            # Reopen and revalidate instead of trusting FTS output/status.
            checked=self.check_evidence(hit['evidence_id'])
            if checked is not None and checked['review_status']=='unreviewed':
                result.append(checked)
        return result

    def check_evidence(self,evidence_id: str) -> dict | None:
        if not isinstance(evidence_id,str) or re.fullmatch(r'bank_ev_[0-9a-f]{64}',evidence_id) is None:
            return None
        with closing(_readonly(self.search.path)) as connection:
            _check(connection)
            record=connection.execute('''SELECT c.*,d.document_title,d.document_date,
                d.pdf_sha256,d.page_count FROM bank_chunks c JOIN bank_documents d
                ON d.document_id=c.document_id WHERE c.evidence_id=?''',(evidence_id,)).fetchone()
        if record is None:
            return None
        row=dict(record)
        try:
            if row['extraction_method'] not in ('ocr','text_layer'):
                return None
            _integer(row['page_number'],'page number',1)
            _integer(row['chunk_index'],'chunk index')
            _integer(row['page_count'],'page count',1)
            _date(row['document_date'])
            _text(row['text'],'evidence text')
            _text(row['document_title'],'document title',1000)
            if row['page_number']>row['page_count']:
                return None
            if document_id(row['pdf_sha256'])!=row['document_id']:
                return None
            if make_evidence_id(row['document_id'],row['page_number'],row['chunk_index'])!=row['evidence_id']:
                return None
            if content_checksum(row)!=row['content_sha256']:
                return None
            if row['original_qa_status'] not in ('PENDING','PASS','FIX','REJECT'):
                return None
            expected='rejected' if row['original_qa_status']=='REJECT' else 'unreviewed'
            if row['review_status']!=expected:
                return None  # Never trust a DB flag as a human confirmation.
            payload={key:row[key] for key in ('evidence_id','document_id','document_title',
                'document_date','page_number','chunk_index','text','extraction_method','review_status')}
            payload['source_kind']='bank_pdf'
            return BankEvidence.model_validate(payload).model_dump(mode='json')
        except (KeyError,TypeError,ValueError):
            return None
