"""BANK-01: explicitly synthetic PDF/OCR packets; no real bank text or network."""
from copy import deepcopy
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

PdfWriter=pytest.importorskip("pypdf",reason="Install requirements-bank-offline.txt for optional offline PDF tests").PdfWriter

from app.modules.bank_analytics import offline as bank
from app.modules.bank_analytics.__main__ import main


def dump(path,value):
    path.write_text(json.dumps(value,ensure_ascii=True),encoding='utf-8')


def refresh_manifest(root):
    meta=json.loads((root/'source_manifest.json').read_text())
    for key in ('pdf','ocr'):
        meta[key]['sha256']=bank.sha((root/meta[key]['name']).read_bytes())
    dump(root/'source_manifest.json',meta)


@pytest.fixture
def packet(tmp_path):
    root=tmp_path/'synthetic-private-packet'
    root.mkdir()
    writer=PdfWriter()
    writer.add_blank_page(width=100,height=100)
    with (root/'synthetic.pdf').open('wb') as handle:
        writer.write(handle)
    # These are fabricated unit-test observations, never represented as actual
    # OCR or real bank facts. Blank synthetic PDF supplies page-count provenance.
    lines=['23 октября 2026 г.', 'Синтетическая ключевая ставка для теста.',
           'Синтетическая ключевая ставка и кредит.', 'Синтетический транспорт и сталь.']
    dump(root/'synthetic-ocr.json',{'lines':[{'text':text} for text in lines]})
    rows=[dict(candidate_id=f'synthetic-{i}',document_id='synthetic-doc',
        document_title='Искусственный QA документ',document_date='2026-10-23',page_number=1,
        chunk_index=i,extracted_text=lines[i+1],extraction_method='ocr',verification='PENDING',
        reviewed_by=None,source_reference='synthetic.pdf#page=1',source_extraction='synthetic-ocr.json',
        ocr_line_indices=[i+1]) for i in range(3)]
    dump(root/'qa_candidates.json',rows)
    dump(root/'source_manifest.json',{'pdf':{'name':'synthetic.pdf','sha256':'','page_count':1},
                                   'ocr':{'name':'synthetic-ocr.json','sha256':''}})
    refresh_manifest(root)
    return root


@pytest.fixture
def index(packet,tmp_path):
    output=tmp_path/'bank_search.sqlite'
    bank.build_index(packet,output)
    return output


def mutate(packet,change):
    rows=json.loads((packet/'qa_candidates.json').read_text())
    change(rows)
    dump(packet/'qa_candidates.json',rows)


def test_build_real_fts_schema_and_unreviewed_only(index):
    search=bank.OfflineBankSearch(index)
    snap=search.snapshot()
    assert len(snap['bank_chunks'])==3 and len(snap['bank_documents'])==1
    assert {r['review_status'] for r in snap['bank_chunks']}=={'unreviewed'}
    assert snap['bank_chunks'][0]['evidence_id'].startswith('bank_ev_')
    with sqlite3.connect(index) as con:
        assert con.execute('SELECT count(*) FROM bank_chunks_fts').fetchone()[0]==3
        assert con.execute('PRAGMA application_id').fetchone()[0]==bank.APPLICATION_ID


def test_russian_exact_words_search_and_private_metadata(index):
    rows=bank.OfflineBankSearch(index).search('ключевая ставка')
    assert len(rows)==2
    assert {row['candidate_id'] for row in rows}=={'synthetic-0','synthetic-1'}
    for row in rows:
        assert row['document_date']=='2026-10-23' and row['page_number']==1
        assert Path(row['source_path']).is_file()
        assert row['extraction_method']=='ocr' and row['review_status']=='unreviewed'
        assert '[ставка]' in row['snippet']


@pytest.mark.parametrize('query',['','  ','***','__','неизвестноесловодлятеста'])
def test_empty_or_unrelated(index,query):
    assert bank.OfflineBankSearch(index).search(query)==[]


def test_prefix_search_is_explicit_fts_not_morphology(index):
    assert len(bank.OfflineBankSearch(index).search('ключев* AND ставк*',fts=True))==2
    assert bank.OfflineBankSearch(index).search('ключевой ставки')==[]


@pytest.mark.parametrize('query',['"unterminated','AND','unknown_column:test','x NEAR(','\"; DROP TABLE candidates; --'])
def test_invalid_fts_is_controlled_and_never_sql(index,query):
    search=bank.OfflineBankSearch(index)
    before=search.snapshot()
    with pytest.raises(bank.SearchQueryError):
        search.search(query,fts=True)
    assert search.snapshot()==before


def test_plain_sql_injection_is_bound_literal_tokens(index):
    search=bank.OfflineBankSearch(index)
    before=search.snapshot()
    assert search.search("'; DROP TABLE candidates; --")==[]
    assert search.snapshot()==before


@pytest.mark.parametrize('query,limit',[('x'*301,5),('x',0),('x',51),('x',True),('x',1.5),('x '*33,1)])
def test_query_and_result_bounds(index,query,limit):
    with pytest.raises(bank.SearchQueryError):
        bank.OfflineBankSearch(index).search(query,limit=limit)


def test_bm25_ties_are_stable_by_page_chunk_and_id(packet,tmp_path):
    data=json.loads((packet/'synthetic-ocr.json').read_text())
    data['lines'][2]['text']=data['lines'][1]['text']
    dump(packet/'synthetic-ocr.json',data);refresh_manifest(packet)
    mutate(packet,lambda rows: rows[1].update(extracted_text=rows[0]['extracted_text']))
    path=tmp_path/'tie.sqlite';bank.build_index(packet,path)
    search=bank.OfflineBankSearch(path)
    first=search.search('ставка')
    assert [r['chunk_index'] for r in first]==[0,1]
    assert all(search.search('ставка')==first for _ in range(3))


def test_identical_duplicate_collapsed(packet,tmp_path):
    mutate(packet,lambda rows: rows.append(deepcopy(rows[0])))
    report=bank.build_index(packet,tmp_path/'duplicates.sqlite')
    assert report['input_rows']==4 and report['indexed_rows']==3 and report['exact_duplicates']==1


@pytest.mark.parametrize('change',[
    lambda r:r.append(dict(r[0],extracted_text='conflicting text')),
    lambda r:r.append(dict(r[0],candidate_id='synthetic-other')),
    lambda r:r[0].update(page_number=2,source_reference='synthetic.pdf#page=2'),
    lambda r:r[0].update(page_number=0),
    lambda r:r[0].update(chunk_index=-1),
    lambda r:r[0].update(document_id=''),
    lambda r:r[0].update(document_date='2026-02-30'),
    lambda r:r[0].update(document_date='2026-10-22'),
    lambda r:r[0].update(document_date='20261023'),
    lambda r:r[0].update(reviewed_by='Not a real review'),
    lambda r:r[0].update(review_status='reviewed'),
    lambda r:r[0].update(extracted_text=''),
    lambda r:r[0].update(extracted_text='bad\ufffdtext'),
    lambda r:r[0].update(extracted_text='\ud800'),
    lambda r:r[0].update(extraction_method='invented'),
    lambda r:r[0].update(source_reference='other.pdf#page=1'),
    lambda r:r[0].update(source_extraction='../outside.json'),
    lambda r:r[0].update(ocr_line_indices=[999]),
    lambda r:r[0].update(ocr_line_indices=[1,1]),
])
def test_bad_rows_fail_atomically(packet,tmp_path,change):
    mutate(packet,change)
    output=tmp_path/'invalid.sqlite'
    with pytest.raises(bank.BankIndexError):
        bank.build_index(packet,output)
    assert not output.exists() and not output.with_name(output.name+'.build-lock').exists()


def test_unknown_date_stays_null(packet,tmp_path):
    mutate(packet,lambda rows:[row.update(document_date=None) for row in rows])
    output=tmp_path/'null-date.sqlite';bank.build_index(packet,output)
    assert bank.OfflineBankSearch(output).search('ставка')[0]['document_date'] is None


@pytest.mark.parametrize('name',['synthetic.pdf','synthetic-ocr.json'])
def test_missing_document_or_ocr_fails(packet,tmp_path,name):
    (packet/name).unlink()
    with pytest.raises(bank.BankIndexError):
        bank.build_index(packet,tmp_path/'missing.sqlite')


def test_corrupt_pdf_and_manifest_hash_mismatch(packet,tmp_path):
    (packet/'synthetic.pdf').write_bytes(b'not a PDF')
    with pytest.raises(bank.BankIndexError,match='checksum'):
        bank.build_index(packet,tmp_path/'bad.sqlite')
    refresh_manifest(packet)
    with pytest.raises(bank.BankIndexError,match='inspect'):
        bank.build_index(packet,tmp_path/'bad.sqlite')


def test_missing_fts5_is_explicit_without_published_output(packet,tmp_path,monkeypatch):
    monkeypatch.setattr(bank,'SCHEMA','CREATE VIRTUAL TABLE x USING fts5_not_available(text);')
    output=tmp_path/'no-fts.sqlite'
    with pytest.raises(bank.BankIndexError,match='FTS5'):
        bank.build_index(packet,output)
    assert not output.exists()


def test_read_only_search_does_not_modify_bytes_or_status(index):
    before=hashlib.sha256(index.read_bytes()).hexdigest()
    search=bank.OfflineBankSearch(index)
    search.search('ставка');search.snapshot()
    with bank._readonly(index) as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("UPDATE bank_chunks SET review_status='reviewed'")
    assert hashlib.sha256(index.read_bytes()).hexdigest()==before
    with sqlite3.connect(index) as con:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE bank_chunks SET review_status='reviewed'")


def test_full_rebuild_same_inputs_logically_identical(packet,index):
    before=bank.OfflineBankSearch(index).snapshot()
    hits=bank.OfflineBankSearch(index).search('ставка')
    with pytest.raises(bank.BankIndexError,match='exists'):
        bank.build_index(packet,index)
    bank.build_index(packet,index,rebuild=True)
    assert bank.OfflineBankSearch(index).snapshot()==before
    assert bank.OfflineBankSearch(index).search('ставка')==hits


def test_failed_rebuild_preserves_previous_complete_index(packet,index):
    before=index.read_bytes()
    mutate(packet,lambda r:r[0].update(extracted_text=''))
    with pytest.raises(bank.BankIndexError):
        bank.build_index(packet,index,rebuild=True)
    assert index.read_bytes()==before


def test_production_style_database_is_never_written(packet,tmp_path):
    catalog=tmp_path/'catalog.sqlite'
    with sqlite3.connect(catalog) as con:
        con.execute('CREATE TABLE companies (id TEXT)');con.execute("INSERT INTO companies VALUES ('synthetic')")
    before=catalog.read_bytes()
    with pytest.raises(bank.BankIndexError,match='production'):
        bank.build_index(packet,catalog,rebuild=True)
    with pytest.raises(bank.BankIndexError):
        bank.OfflineBankSearch(catalog)
    assert catalog.read_bytes()==before


def test_index_output_inside_git_is_rejected(packet,tmp_path):
    repo=tmp_path/'repo';repo.mkdir();(repo/'.git').mkdir()
    with pytest.raises(bank.BankIndexError,match='outside Git'):
        bank.build_index(packet,repo/'private.sqlite')
    assert not (repo/'private.sqlite').exists()


def test_cli_json_bounded_no_full_text_unless_requested(index,capsys):
    args=['search','ставка','--index',str(index),'--json','--limit','1']
    assert main(args)==0
    rows=json.loads(capsys.readouterr().out)
    assert len(rows)==1 and 'text' not in rows[0] and 'provenance_json' not in rows[0]
    assert main(args+['--include-text'])==0
    assert 'text' in json.loads(capsys.readouterr().out)[0]


def test_cli_bad_fts_returns_nonzero_without_private_text(index,capsys):
    assert main(['search','"bad','--fts','--index',str(index)])==2
    output=capsys.readouterr()
    assert output.out=='' and 'Invalid' in output.err and '"bad' not in output.err


def test_conflicting_id_with_valid_ocr_is_rejected(packet,tmp_path):
    def conflict(rows):
        rows.append(dict(rows[0],extracted_text=rows[1]['extracted_text'],ocr_line_indices=rows[1]['ocr_line_indices']))
    mutate(packet,conflict)
    with pytest.raises(bank.BankIndexError,match='Conflicting candidate ID'):
        bank.build_index(packet,tmp_path/'conflict.sqlite')


def test_document_metadata_conflict_is_rejected(packet,tmp_path):
    mutate(packet,lambda rows:rows[1].update(document_title='Different synthetic title'))
    with pytest.raises(bank.BankIndexError,match='document metadata'):
        bank.build_index(packet,tmp_path/'conflict.sqlite')


def test_manual_transcription_retains_internal_method(packet,tmp_path):
    rows=json.loads((packet/'qa_candidates.json').read_text())
    dump(packet/'manual-baseline.json',[dict(evidence_id=rows[0]['candidate_id'],
        extracted_text=rows[0]['extracted_text'],document_date=rows[0]['document_date'],page_number=1)])
    rows[0].update(extraction_method='manual_transcription',source_extraction='manual-baseline.json')
    dump(packet/'qa_candidates.json',rows)
    output=tmp_path/'manual.sqlite';bank.build_index(packet,output)
    row=next(r for r in bank.OfflineBankSearch(output).search('ставка') if r['candidate_id']=='synthetic-0')
    assert row['extraction_method']=='manual_transcription' and row['review_status']=='unreviewed'
    assert row['evidence_id'].startswith('bank_ev_')


def test_captured_ocr_is_not_implicitly_bound_to_other_page(packet,tmp_path):
    writer=PdfWriter();writer.add_blank_page(width=100,height=100);writer.add_blank_page(width=100,height=100)
    with (packet/'synthetic.pdf').open('wb') as handle:writer.write(handle)
    meta=json.loads((packet/'source_manifest.json').read_text());meta['pdf']['page_count']=2
    dump(packet/'source_manifest.json',meta);refresh_manifest(packet)
    mutate(packet,lambda rows:rows[0].update(page_number=2,source_reference='synthetic.pdf#page=2'))
    with pytest.raises(bank.BankIndexError,match='page 1 only'):
        bank.build_index(packet,tmp_path/'wrong-page.sqlite')


def test_ocr_checksum_mismatch_is_rejected(packet,tmp_path):
    (packet/'synthetic-ocr.json').write_text('{}')
    with pytest.raises(bank.BankIndexError,match='OCR checksum'):
        bank.build_index(packet,tmp_path/'tampered.sqlite')


def test_malformed_ocr_structure_is_controlled(packet,tmp_path):
    dump(packet/'synthetic-ocr.json',[]);refresh_manifest(packet)
    with pytest.raises(bank.BankIndexError,match='OCR lines'):
        bank.build_index(packet,tmp_path/'bad-ocr.sqlite')


def test_full_rebuild_removes_deleted_candidates(packet,index):
    mutate(packet,lambda rows:rows.pop())
    bank.build_index(packet,index,rebuild=True)
    assert len(bank.OfflineBankSearch(index).snapshot()['bank_chunks'])==2
    assert bank.OfflineBankSearch(index).search('транспорт')==[]


def test_other_builder_lock_is_not_removed(packet,tmp_path):
    output=tmp_path/'locked.sqlite';lock=output.with_name(output.name+'.build-lock')
    lock.write_text('synthetic other build')
    with pytest.raises(bank.BankIndexError,match='Another build'):
        bank.build_index(packet,output)
    assert lock.read_text()=='synthetic other build' and not output.exists()


def test_invalid_unicode_query_is_controlled(index):
    with pytest.raises(bank.SearchQueryError,match='Unicode'):
        bank.OfflineBankSearch(index).search('\ud800',fts=True)


# Stage 2A: all review examples below are synthetic unit inputs, never real PASS.
from app.contracts.bank import BankEvidence
from app.modules.bank_analytics.adapter import BankSearchAdapter
from app.modules.bank_analytics.export import export_package
import shutil


def test_stable_document_id_uses_full_pdf_sha():
    digest='a'*64
    assert bank.document_id(digest)=='bank_doc_'+digest
    assert bank.document_id('b'+digest[1:])!=bank.document_id(digest)
    with pytest.raises(bank.BankIndexError):bank.document_id('short')


def test_evidence_id_exact_domain_separated_algorithm():
    doc=bank.document_id('a'*64)
    expected='bank_ev_'+hashlib.sha256(json.dumps(['bank-evidence-id-v1',doc,1,0],separators=(',',':')).encode()).hexdigest()
    assert bank.evidence_id(doc,1,0)==expected
    assert len({bank.evidence_id(doc,1,0),bank.evidence_id(doc,2,0),bank.evidence_id(doc,1,1)})==3


def test_ids_and_content_hash_do_not_depend_on_packet_path(packet,index,tmp_path):
    other=tmp_path/'relocated-packet';shutil.copytree(packet,other)
    destination=tmp_path/'relocated.sqlite';bank.build_index(other,destination)
    a=bank.OfflineBankSearch(index).snapshot();b=bank.OfflineBankSearch(destination).snapshot()
    assert a['bank_documents'][0]['document_id']==b['bank_documents'][0]['document_id']
    assert [(r['evidence_id'],r['content_sha256']) for r in a['bank_chunks']]==[(r['evidence_id'],r['content_sha256']) for r in b['bank_chunks']]


def test_text_change_keeps_coordinate_id_but_changes_checksum_and_drops_source_pass(packet,index):
    before={r['candidate_id']:r for r in bank.OfflineBankSearch(index).snapshot()['bank_chunks']}
    capture=json.loads((packet/'synthetic-ocr.json').read_text());capture['lines'][1]['text']+=' Новый синтетический текст.'
    dump(packet/'synthetic-ocr.json',capture);refresh_manifest(packet)
    mutate(packet,lambda rows:rows[0].update(extracted_text=capture['lines'][1]['text'],verification='PASS',reviewed_by='Synthetic reviewer only'))
    bank.build_index(packet,index,rebuild=True)
    after={r['candidate_id']:r for r in bank.OfflineBankSearch(index).snapshot()['bank_chunks']}
    assert before['synthetic-0']['evidence_id']==after['synthetic-0']['evidence_id']
    assert before['synthetic-0']['content_sha256']!=after['synthetic-0']['content_sha256']
    assert after['synthetic-0']['review_status']=='unreviewed'


def test_id_independent_of_qa_status_and_reject_is_excluded(packet,index):
    before=bank.OfflineBankSearch(index).snapshot()['bank_chunks']
    mutate(packet,lambda rows:rows[0].update(verification='REJECT',reviewed_by='Synthetic reviewer only'))
    bank.build_index(packet,index,rebuild=True)
    after=bank.OfflineBankSearch(index).snapshot()['bank_chunks']
    assert [(r['evidence_id'],r['content_sha256']) for r in before]==[(r['evidence_id'],r['content_sha256']) for r in after]
    rejected=next(r for r in after if r['candidate_id']=='synthetic-0')
    adapter=BankSearchAdapter(index)
    assert adapter.check_evidence(rejected['evidence_id'])['review_status']=='rejected'
    assert rejected['evidence_id'] not in {r['evidence_id'] for r in adapter.search_bank_analytics('ставка')}


def test_forced_identity_collision_fails_before_publication(packet,tmp_path,monkeypatch):
    monkeypatch.setattr(bank,'evidence_id',lambda *args:'forced-test-collision')
    target=tmp_path/'collision.sqlite'
    with pytest.raises(bank.BankIndexError,match='collision'):bank.build_index(packet,target)
    assert not target.exists()


def test_adapter_returns_exact_valid_public_dtos_and_rechecks_by_id(index):
    adapter=BankSearchAdapter(index)
    results=adapter.search_bank_analytics('ключевая ставка')
    assert len(results)==2
    for row in results:
        assert BankEvidence.model_validate(row).model_dump(mode='json')==row
        assert adapter.check_evidence(row['evidence_id'])==row
        assert row['review_status']=='unreviewed'
        assert 'candidate_id' not in row and 'source_path' not in row


@pytest.mark.parametrize('value',['\ud800','bank_ev_'+'0'*64,'',None,123,"'; DROP TABLE bank_chunks; --"])
def test_adapter_missing_or_invalid_id_is_none(index,value):
    assert BankSearchAdapter(index).check_evidence(value) is None


def test_adapter_rereads_database_instead_of_cached_search_status(index):
    adapter=BankSearchAdapter(index);row=adapter.search_bank_analytics('ставка')[0]
    with sqlite3.connect(index) as con:
        con.execute("UPDATE bank_chunks SET original_qa_status='REJECT',review_status='rejected' WHERE evidence_id=?",(row['evidence_id'],))
    assert adapter.check_evidence(row['evidence_id'])['review_status']=='rejected'
    assert row['evidence_id'] not in {r['evidence_id'] for r in adapter.search_bank_analytics('ставка')}


@pytest.mark.parametrize('table,field,value',[
    ('bank_chunks','text','synthetic tampered text'),
    ('bank_chunks','evidence_id','wrong-id'),
    ('bank_chunks','content_sha256','0'*64),
    ('bank_chunks','page_number',999),
    ('bank_documents','document_title','Changed synthetic metadata'),
    ('bank_documents','document_date','invalid date'),
    ('bank_documents','pdf_sha256','f'*64),
    ('bank_documents','page_count',999),
])
def test_check_evidence_rejects_tampered_metadata(index,table,field,value):
    adapter=BankSearchAdapter(index);row=adapter.search_bank_analytics('ставка')[0]
    # table/column are fixed test constants, never passed to product SQL.
    with sqlite3.connect(index) as con:
        if table=='bank_chunks':
            con.execute(f'UPDATE {table} SET {field}=? WHERE evidence_id=?',(value,row['evidence_id']))
        else:
            con.execute(f'UPDATE {table} SET {field}=?',(value,))
    assert adapter.check_evidence(row['evidence_id']) is None
    if field=='evidence_id':assert adapter.check_evidence(value) is None


def test_tampered_reviewed_flag_is_never_accepted(index):
    adapter=BankSearchAdapter(index);row=adapter.search_bank_analytics('ставка')[0]
    with sqlite3.connect(index) as con:
        con.execute('PRAGMA ignore_check_constraints=ON')
        con.execute("UPDATE bank_chunks SET review_status='reviewed'")
    assert adapter.check_evidence(row['evidence_id']) is None


def test_manual_is_internal_only_and_not_mislabeled(packet,tmp_path):
    rows=json.loads((packet/'qa_candidates.json').read_text())
    dump(packet/'baseline.json',[dict(evidence_id=rows[0]['candidate_id'],extracted_text=rows[0]['extracted_text'],document_date=rows[0]['document_date'],page_number=1)])
    rows[0].update(extraction_method='manual_transcription',source_extraction='baseline.json');dump(packet/'qa_candidates.json',rows)
    target=tmp_path/'manual-adapter.sqlite';bank.build_index(packet,target)
    internal=bank.OfflineBankSearch(target).search('ставка')
    manual=next(r for r in internal if r['extraction_method']=='manual_transcription')
    assert manual['export_exclusion_reason']=='manual_transcription_not_in_BankEvidence'
    adapter=BankSearchAdapter(target)
    assert adapter.check_evidence(manual['evidence_id']) is None
    assert all(r['extraction_method']=='ocr' for r in adapter.search_bank_analytics('ставка'))
    manifest=export_package(target,tmp_path/'private-manual-export')
    assert manifest['exported_bank_evidence']==2 and len(manifest['excluded'])==1


def test_adapter_is_read_only_byte_for_byte(index):
    before=index.read_bytes();adapter=BankSearchAdapter(index)
    for row in adapter.search_bank_analytics('ставка'):adapter.check_evidence(row['evidence_id'])
    assert index.read_bytes()==before


def test_private_export_backup_jsonl_hashes_and_no_overwrite(index,tmp_path):
    before=index.read_bytes();target=tmp_path/'private-package'
    manifest=export_package(index,target)
    assert manifest['schema_version']==2 and manifest['review_status_counts']['reviewed']==0
    assert len(manifest['candidate_to_evidence_id'])==3
    assert len(manifest['content_sha256_by_evidence_id'])==3
    assert len(list(target.iterdir()))==4
    for name,info in manifest['files'].items():assert bank.sha((target/name).read_bytes())==info['sha256']
    rows=[json.loads(line) for line in (target/'bank_evidence.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(rows)==3 and all(BankEvidence.model_validate(row).review_status=='unreviewed' for row in rows)
    assert index.read_bytes()==before
    saved_manifest=(target/'manifest.json').read_bytes()
    assert json.loads(saved_manifest)==manifest
    package_hashes={p.name:bank.sha(p.read_bytes()) for p in target.iterdir()}
    assert package_hashes['manifest.json']==bank.sha(saved_manifest)
    with pytest.raises(bank.BankIndexError,match='new'):export_package(index,target)
    assert {p.name:bank.sha(p.read_bytes()) for p in target.iterdir()}==package_hashes
    assert index.read_bytes()==before


@pytest.mark.parametrize('failure', ['sync', 'publish'])
def test_export_io_failure_cleans_staging_without_publication(index,tmp_path,monkeypatch,failure):
    from app.modules.bank_analytics import export as bank_export
    before=index.read_bytes()
    existing={p.name for p in tmp_path.iterdir()}
    target=tmp_path/'synthetic-failed-export'
    def fail(*args):
        raise OSError('Synthetic export I/O failure')
    monkeypatch.setattr(bank_export.os,'fsync' if failure=='sync' else 'rename',fail)
    with pytest.raises(OSError,match='Synthetic export I/O failure'):
        export_package(index,target)
    assert not target.exists()
    assert {p.name for p in tmp_path.iterdir()}==existing
    assert index.read_bytes()==before


def test_export_corrupt_record_fails_without_partial_package(index,tmp_path):
    with sqlite3.connect(index) as con:con.execute("UPDATE bank_chunks SET text='changed'")
    target=tmp_path/'bad-export'
    with pytest.raises(bank.BankIndexError):export_package(index,target)
    assert not target.exists()


def test_legacy_schema_rebuild_is_full_replacement(packet,tmp_path):
    target=tmp_path/'legacy.sqlite'
    with closing(sqlite3.connect(target)) as con, con:
        con.execute('CREATE TABLE bank_meta(key TEXT PRIMARY KEY,value TEXT)')
        con.execute("INSERT INTO bank_meta VALUES ('format',?)",(bank.LEGACY_FORMAT,))
        con.execute('CREATE TABLE old_only(x TEXT)')
        con.execute(f'PRAGMA application_id={bank.APPLICATION_ID}');con.execute('PRAGMA user_version=1')
    with pytest.raises(bank.BankIndexError,match='rebuild'):bank.OfflineBankSearch(target)
    bank.build_index(packet,target,rebuild=True)
    assert len(bank.OfflineBankSearch(target).snapshot()['bank_chunks'])==3
    with sqlite3.connect(target) as con:
        assert con.execute('PRAGMA user_version').fetchone()[0]==2
        assert con.execute("SELECT count(*) FROM sqlite_master WHERE name='old_only'").fetchone()[0]==0


def test_changed_ocr_boundaries_invalidate_content_without_changing_id(packet,index):
    before=next(r for r in bank.OfflineBankSearch(index).snapshot()['bank_chunks'] if r['candidate_id']=='synthetic-0')
    mutate(packet,lambda rows:rows[0].update(ocr_line_indices=[1,2]))
    bank.build_index(packet,index,rebuild=True)
    after=next(r for r in bank.OfflineBankSearch(index).snapshot()['bank_chunks'] if r['candidate_id']=='synthetic-0')
    assert before['text']==after['text'] and before['evidence_id']==after['evidence_id']
    assert before['content_sha256']!=after['content_sha256'] and after['review_status']=='unreviewed'


def test_full_rebuild_never_carries_old_confirmation_flags(packet,index):
    with closing(sqlite3.connect(index)) as con, con:
        con.execute('PRAGMA ignore_check_constraints=ON')
        con.execute("UPDATE bank_chunks SET review_status='reviewed'")
    bank.build_index(packet,index,rebuild=True)
    assert {row['review_status'] for row in bank.OfflineBankSearch(index).snapshot()['bank_chunks']}=={'unreviewed'}


def test_private_export_cannot_publish_inside_git(index,tmp_path):
    repo=tmp_path/'git-repo';repo.mkdir();(repo/'.git').mkdir()
    with pytest.raises(bank.BankIndexError,match='outside Git'):export_package(index,repo/'package')
    assert not (repo/'package').exists()


def test_adapter_protocol_keyword_arguments(index):
    adapter=BankSearchAdapter(index)
    rows=adapter.search_bank_analytics(query='ставка')
    assert rows and adapter.check_evidence(evidence_id=rows[0]['evidence_id'])==rows[0]
    assert adapter.check_evidence(evidence_id='absent') is None


# Live 25.10: the agent passes title+summary of a real news item (20-30 words). AND over
# exact word forms gave 0 candidates even for the key rate decision, and >32 words failed.
LONG_NEWS=('Банк России 23 октября сохранил ключевую ставку, а ставки по кредитам и вкладам '
           'пока высоки: рост цен и спрос в ряде отраслей идут выше плана, банки и фирмы ждут '
           'новых шагов, но сам совет пока не дал знак о том, что в конце года ставку снизят')


def test_agent_search_finds_inflected_words_in_a_long_news_text(index):
    assert len(LONG_NEWS.split())>32
    rows=BankSearchAdapter(index).search_bank_analytics(LONG_NEWS)
    assert {row['chunk_index'] for row in rows}=={0,1}
    assert {row['review_status'] for row in rows}=={'unreviewed'}


@pytest.mark.parametrize('query',[
    'Банк России приглашает студентов принять участие в чемпионате по кибербезопасности',
    'Синтетический чемпионат для студентов',  # one shared stem out of three is not a match
])
def test_agent_search_needs_two_meaningful_words(index,query):
    assert BankSearchAdapter(index).search_bank_analytics(query)==[]


def test_keyword_query_drops_generic_words_numbers_and_caps_terms():
    expression,stems=bank.keyword_query('Банк России: ключевую ставку 16,5% сохранили в октябре 2026 года')
    assert stems==['ключев','ставк','сохран']
    assert expression=='("ключев"* AND ("ставк"* OR "сохран"*)) OR ("ставк"* AND ("сохран"*))'
    assert bank.keyword_query('ставками')==('"ставк"*',['ставк'])
    many=' '.join(chr(1072+i)*2+'слово' for i in range(20))  # 20 different stems
    assert len(bank.keyword_query(many)[1])==bank.MAX_KEYWORDS
    assert bank.keyword_query('Банк России, 23.10.2026')is None
    assert bank.keyword_query('Цены выросли')[1]==['цен','вырос']
    assert bank.keyword_query('цены ценах коэффициент')[1]==['цен','коэффи']  # nested prefixes are one term
    assert bank.keyword_query('ценах цены коэффициент')[1]==['цен','коэффи']
    with pytest.raises(bank.SearchQueryError):
        bank.keyword_query('x'*301)


# Review of PR #88: «цен» and «ценах» both prefix the single word «ценах»; that is one match, not two.
@pytest.mark.parametrize('stems,text,expected',[
    (['цен','ценах','коэффи'],'В ценах',False),
    (['цен','ценах'],'В ценах',False),
    (['цен','ценах'],'цены в ценах',True),
    (['цен','коэффи'],'коэффициент цен',True),
    (['ставк','ставка'],'ставка',False),
    (['ставк'],'ставками',True),
])
def test_keyword_matches_needs_a_separate_word_for_each_stem(stems,text,expected):
    assert bank.keyword_matches(stems,text) is expected


def test_agent_search_does_not_count_one_word_twice(index):
    # «ставка» and «ставками» are nested prefixes of the single word «ставка» in the fragments.
    assert BankSearchAdapter(index).search_bank_analytics('ставка ставками коэффициент')==[]
    assert BankSearchAdapter(index).search_bank_analytics('ставка ставками ключевой')


# Review of PR #88: every case form of a word must give one prefix, in both directions.
@pytest.mark.parametrize('query,text',[
    ('ставками кредитами','ставки и кредиты'),
    ('ставки кредиты','ставками и кредитами'),
    ('ставку кредиту','ставка по кредиту'),
    ('ключевой ставки','ключевую ставку'),
    ('инфляции ценах','инфляция и цены'),
])
def test_keyword_search_matches_other_case_forms_both_ways(query,text):
    assert bank.keyword_matches(bank.keyword_query(query)[1],text)


@pytest.mark.parametrize('query',['ключевыми ставками','ключевой ставки','ключевую ставку'])
def test_agent_search_finds_other_case_forms_in_the_index(index,query):
    assert {row['chunk_index'] for row in BankSearchAdapter(index).search_bank_analytics(query)}=={0,1}


def test_keyword_expression_needs_two_prefixes_before_the_candidate_limit():
    # Review of PR #88: with plain OR, 40 one-word rows filled LIMIT 20 and the only row
    # with both words was lost before the two-word check.
    expression,_=bank.keyword_query('ставка инфляция')
    with closing(sqlite3.connect(':memory:')) as con:
        con.execute("CREATE VIRTUAL TABLE t USING fts5(text, tokenize='unicode61 remove_diacritics 2')")
        con.executemany('INSERT INTO t(text) VALUES (?)',
                        [('ставка ставка ставка',)]*20+[('инфляция инфляция инфляция',)]*20
                        +[('длинный текст '*20+'ставки и инфляции',)])
        rows=con.execute('SELECT text FROM t WHERE t MATCH ? ORDER BY bm25(t) LIMIT 20',(expression,)).fetchall()
    assert len(rows)==1 and 'ставки и инфляции' in rows[0][0]
