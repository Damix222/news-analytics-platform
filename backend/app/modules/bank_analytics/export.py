"""Atomic private transfer package from a consistent SQLite backup, outside Git."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from .adapter import BankSearchAdapter
from .offline import (FORMAT, VERSION, BankIndexError, OfflineBankSearch, _check,
                      _outside_git, _readonly, canonical, sha, content_checksum, document_id, evidence_id)


def export_package(index,destination):
    destination=Path(destination).resolve()
    _outside_git(destination)
    if destination.exists():
        raise BankIndexError('Private export destination must be new')
    destination.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.'+destination.name+'.',dir=destination.parent))
    try:
        copied=stage/'bank_search.sqlite'
        # backup() gives a consistent SQLite snapshot; never move/copy live DB bytes.
        with closing(_readonly(index)) as source, closing(sqlite3.connect(copied)) as target:
            _check(source)
            source.backup(target)
        os.chmod(copied,0o600)
        search=OfflineBankSearch(copied)
        snapshot=search.snapshot()
        adapter=BankSearchAdapter(copied)
        valid=[]
        excluded=[]
        documents={row['document_id']:row for row in snapshot['bank_documents']}
        for row in sorted(snapshot['bank_chunks'],key=lambda r:(r['document_id'],r['page_number'],r['chunk_index'],r['evidence_id'])):
            doc=documents.get(row['document_id'])
            if doc is None:
                raise BankIndexError('Missing export document')
            combined=dict(row,document_title=doc['document_title'],document_date=doc['document_date'],page_count=doc['page_count'])
            if (document_id(doc['pdf_sha256'])!=row['document_id'] or
                evidence_id(row['document_id'],row['page_number'],row['chunk_index'])!=row['evidence_id'] or
                content_checksum(combined)!=row['content_sha256']):
                raise BankIndexError('Export record checksum/identity mismatch')
            dto=adapter.check_evidence(row['evidence_id'])
            if dto is not None:
                valid.append(dto)
            elif row['extraction_method']=='manual_transcription':
                excluded.append({'candidate_id':row['candidate_id'],'evidence_id':row['evidence_id'],
                    'reason':'manual_transcription_not_in_BankEvidence'})
            else:
                raise BankIndexError('Invalid exportable record; refusing partial package')
        jsonl=''.join(canonical(row)+'\n' for row in valid).encode('utf-8')
        (stage/'bank_evidence.jsonl').write_bytes(jsonl)
        statuses={status:sum(row['review_status']==status for row in snapshot['bank_chunks']) for status in ('unreviewed','reviewed','rejected')}
        qa=f'''# BANK-01 private OCR QA — stage 2A

Offline schema: {VERSION}; chunks: {len(snapshot['bank_chunks'])}; BankEvidence JSONL: {len(valid)}.
Statuses: {canonical(statuses)}. Human review is not inferred from OCR or search.
Excluded manual candidates: {len(excluded)}, kept in SQLite with original method.
PDF originals are not included; verify PDF checksums against privately supplied originals.
Captured OCR can omit lines. Content hashes and metadata checks are not fact verification.
No AI/HTTP/production integration or reviewed import is included.
Full rebuild invalidates confirmations, including any source PASS; backend owns acceptance.
'''
        (stage/'OCR_QA_REPORT.md').write_text(qa,encoding='utf-8')
        manifest={'format':FORMAT,'schema_version':VERSION,'id_algorithm':'bank-evidence-id-v1',
            'chunks':len(snapshot['bank_chunks']),'exported_bank_evidence':len(valid),
            'review_status_counts':statuses,'excluded':excluded,
            'content_sha256_by_evidence_id':{row['evidence_id']:row['content_sha256'] for row in snapshot['bank_chunks']},
            'candidate_to_evidence_id':{row['candidate_id']:row['evidence_id'] for row in snapshot['bank_chunks']},
            'documents':[{'document_id':row['document_id'],'pdf_sha256':row['pdf_sha256'],
                'document_date':row['document_date'],'page_count':row['page_count']} for row in snapshot['bank_documents']],
            'files':{name:{'sha256':sha((stage/name).read_bytes()),'bytes':(stage/name).stat().st_size}
                     for name in ('bank_search.sqlite','bank_evidence.jsonl','OCR_QA_REPORT.md')}}
        (stage/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        for path in stage.iterdir():
            os.chmod(path,0o600)
            # Windows fsync requires a writable descriptor; synchronize without writing.
            with path.open('r+b') as handle:
                os.fsync(handle.fileno())
        # Destination must remain new; rename refuses existing nonempty packages.
        if destination.exists():
            raise BankIndexError('Export destination appeared during build')
        os.rename(stage,destination)
        return manifest
    finally:
        if stage.exists():
            shutil.rmtree(stage)
