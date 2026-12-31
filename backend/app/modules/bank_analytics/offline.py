"""BANK-01 private, standalone FTS5 index. Stable IDs, no automatic human review."""
from contextlib import closing
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

APPLICATION_ID = 0x42414E4B
VERSION = 2
FORMAT = 'bank-offline-evidence-v2'
LEGACY_FORMAT = 'bank-offline-candidates-v1'
MAX_QUERY = 300
MAX_LIMIT = 50


class BankIndexError(ValueError):
    """Actionable offline input/index error, without private text."""


class SearchQueryError(BankIndexError):
    pass


SCHEMA = '''
CREATE TABLE bank_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE bank_documents (
 document_id TEXT PRIMARY KEY, document_title TEXT NOT NULL,
 document_date TEXT, pdf_sha256 TEXT NOT NULL CHECK(length(pdf_sha256)=64),
 page_count INTEGER NOT NULL CHECK(page_count>0), source_path TEXT NOT NULL);
CREATE TABLE bank_chunks (
 evidence_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL UNIQUE,
 document_id TEXT NOT NULL REFERENCES bank_documents(document_id),
 page_number INTEGER NOT NULL CHECK(page_number>=1), chunk_index INTEGER NOT NULL CHECK(chunk_index>=0),
 text TEXT NOT NULL CHECK(length(trim(text))>0),
 extraction_method TEXT NOT NULL CHECK(extraction_method IN ('ocr','text_layer','manual_transcription')),
 original_qa_status TEXT NOT NULL CHECK(original_qa_status IN ('PENDING','PASS','FIX','REJECT')),
 review_status TEXT NOT NULL CHECK(review_status IN ('unreviewed','rejected')),
 source_reference TEXT NOT NULL, provenance_json TEXT NOT NULL,
 content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64),
 UNIQUE(document_id,page_number,chunk_index));
CREATE VIRTUAL TABLE bank_chunks_fts USING fts5(
 text, content='bank_chunks', content_rowid='rowid', tokenize='unicode61 remove_diacritics 2');
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _file(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise BankIndexError('Source reference must be relative to the private packet')
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise BankIndexError('Missing source file or reference outside the private packet')
    return path


def _parse_json(data):
    try:
        return json.loads(data.decode('utf-8-sig'))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise BankIndexError('Invalid UTF-8 JSON input') from exc


def _json(path):
    return _parse_json(path.read_bytes())


def _text(value, field, maximum=100000):
    if not isinstance(value, str) or not value.strip() or len(value)>maximum or '\x00' in value or '\ufffd' in value:
        raise BankIndexError(f'Invalid or damaged {field}')
    try:
        value.encode('utf-8',errors='strict')
    except UnicodeError as exc:
        raise BankIndexError(f'Invalid Unicode in {field}') from exc
    return value


def _integer(value, field, minimum=0):
    if type(value) is not int or value<minimum:
        raise BankIndexError(f'Invalid {field}')
    return value


def _date(value):
    if value is None:
        return None
    if not isinstance(value,str):
        raise BankIndexError('Invalid document date')
    try:
        parsed=date.fromisoformat(value)
    except ValueError as exc:
        raise BankIndexError('Invalid document date') from exc
    if parsed.isoformat()!=value:
        raise BankIndexError('Document date must use YYYY-MM-DD')
    return value


MONTHS = ('января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря')


def _load_packet(packet):
    """Validate this stage's one-document JSON QA packet before any DB writes.

    Hash/page/date/OCR-block checks establish a traceable draft, not human truth.
    Manual transcriptions stay explicitly manual and cannot become BankEvidence.
    """
    root=Path(packet).resolve()
    input_path=_file(root,'qa_candidates.json')
    raw=input_path.read_bytes()
    rows=_parse_json(raw)
    manifest=_json(_file(root,'source_manifest.json'))
    if not isinstance(rows,list) or not rows or len(rows)>10000:
        raise BankIndexError('Expected 1..10000 QA candidates')
    try:
        pdf_info=manifest['pdf']
        pdf=_file(root,pdf_info['name'])
        pdf_bytes=pdf.read_bytes()
        pdf_hash=sha(pdf_bytes)
        if pdf_hash!=pdf_info['sha256']:
            raise BankIndexError('PDF checksum mismatch')
        from pypdf import PdfReader
        reader=PdfReader(io.BytesIO(pdf_bytes))
        page_count=len(reader.pages)
        if type(pdf_info['page_count']) is not int or page_count!=pdf_info['page_count']:
            raise BankIndexError('PDF page count mismatch')
    except ImportError as exc:
        raise BankIndexError('Install requirements-bank-offline.txt for offline PDF inspection') from exc
    except BankIndexError:
        raise
    except Exception as exc:
        raise BankIndexError('Cannot inspect source PDF/manifest') from exc
    sources={}
    source_blobs={}
    for key in ('ocr','roi_ocr'):
        info=manifest.get(key)
        if info is None:
            continue
        if not isinstance(info,dict) or not isinstance(info.get('name'),str):
            raise BankIndexError('Malformed captured OCR manifest')
        path=_file(root,info['name'])
        data=path.read_bytes()
        if sha(data)!=info.get('sha256'):
            raise BankIndexError('Captured OCR checksum mismatch')
        capture=_parse_json(data)
        if not isinstance(capture,dict) or not isinstance(capture.get('lines'),list):
            raise BankIndexError('Missing captured OCR lines')
        if any(not isinstance(line,dict) or not isinstance(line.get('text'),str) for line in capture['lines']):
            raise BankIndexError('Malformed captured OCR line')
        sources[info['name']]=(capture,sha(data))
        source_blobs[info['name']]=data
    documents={}
    seen={}
    positions={}
    candidates=[]
    duplicates=0
    for index,row in enumerate(rows):
        try:
            if not isinstance(row,dict):
                raise BankIndexError('Candidate must be an object')
            candidate_id=_text(row['candidate_id'],'candidate ID',256)
            document_id=_text(row['document_id'],'document ID',256)
            title=_text(row['document_title'],'document title',1000)
            doc_date=_date(row['document_date'])
            page=_integer(row['page_number'],'page number',1)
            chunk=_integer(row['chunk_index'],'chunk index')
            if page>page_count:
                raise BankIndexError('Page does not exist in source PDF')
            text=_text(row['extracted_text'],'candidate text')
            method=row['extraction_method']
            if method not in ('ocr','text_layer','manual_transcription'):
                raise BankIndexError('Unknown extraction method')
            qa_status=row['verification']
            if qa_status not in ('PENDING','PASS','FIX','REJECT') or row.get('review_status','unreviewed')!='unreviewed':
                raise BankIndexError('Invalid QA status or attempted automatic reviewed')
            if qa_status=='PENDING' and row.get('reviewed_by') is not None:
                raise BankIndexError('PENDING must have reviewed_by=null')
            reference=row['source_reference']
            if reference!=pdf_info['name']+f'#page={page}':
                raise BankIndexError('Page reference does not match the source PDF')
            source_name=row['source_extraction']
            source_path=_file(root,source_name)
            if source_name not in source_blobs:
                source_blobs[source_name]=source_path.read_bytes()
            provenance={'candidate_file_sha256':sha(raw),'source_file':source_name,
                        'source_file_sha256':sha(source_blobs[source_name]),
                        'date_verification':'page_ocr_unreviewed' if doc_date else 'unknown'}
            provenance['qa_context']={key:row[key] for key in ('assertion_type','statement_period','relation_to_news','notes') if key in row}
            if method in ('ocr','manual_transcription') and page!=1:
                raise BankIndexError('Stage 1 captured sources are bound to page 1 only')
            if method=='ocr':
                if source_name not in sources:
                    raise BankIndexError('OCR source is not in the checksummed manifest')
                capture,_=sources[source_name]
                indices=row['ocr_line_indices']
                if not isinstance(indices,list) or not indices or indices!=sorted(set(indices)):
                    raise BankIndexError('Invalid OCR block indices')
                for number in indices:
                    _integer(number,'OCR block index')
                    if number>=len(capture['lines']):
                        raise BankIndexError('Missing OCR block')
                captured=' '.join(_text(capture['lines'][number]['text'],'OCR line') for number in indices)
                if text not in captured:
                    raise BankIndexError('Text is not a substring of the recorded OCR blocks')
                provenance['ocr_line_indices']=indices
            elif method=='manual_transcription':
                baseline=_parse_json(source_blobs[source_name])
                if not isinstance(baseline,list) or not any(
                    old.get('evidence_id')==candidate_id and old.get('extracted_text')==text
                    and old.get('document_date')==doc_date and old.get('page_number')==page
                    for old in baseline if isinstance(old,dict)):
                    raise BankIndexError('Manual text does not match its original QA baseline')
            elif text not in (reader.pages[page-1].extract_text() or ''):
                raise BankIndexError('Text layer does not contain the candidate')
            if doc_date:
                d=date.fromisoformat(doc_date)
                expected=re.compile(rf'(?<!\d)0?{d.day}\s+{MONTHS[d.month-1]}\s+{d.year}(?!\d)',re.I)
                if not any(expected.search(line.get('text','')) for capture,_ in sources.values() for line in capture['lines']):
                    raise BankIndexError('Date has no captured page-content provenance; use null if unknown')
            doc=(document_id,title,doc_date,pdf_hash,page_count,str(pdf))
            if document_id in documents and documents[document_id]!=doc:
                raise BankIndexError('Conflicting document metadata')
            documents[document_id]=doc
            # This stage supports one source PDF, so aliases cannot masquerade as
            # independent documents/duplicate evidence from the same input.
            if len(documents)>1:
                raise BankIndexError('One PDF packet must have one internal document ID')
            raw_identity=canonical(row)
            if candidate_id in seen:
                if seen[candidate_id]!=raw_identity:
                    raise BankIndexError('Conflicting candidate ID')
                duplicates+=1
                continue
            position=(document_id,page,chunk)
            if position in positions:
                raise BankIndexError('Conflicting document/page/chunk identity')
            seen[candidate_id]=raw_identity
            positions[position]=candidate_id
            candidates.append((candidate_id,document_id,page,chunk,text,method,qa_status,
                               'rejected' if qa_status=='REJECT' else 'unreviewed',reference,canonical(provenance)))
        except (KeyError,TypeError,IndexError,ValueError) as exc:
            # Do not print private source text or arbitrary JSON in diagnostics.
            reason=str(exc) if isinstance(exc,BankIndexError) else 'Malformed candidate fields'
            raise BankIndexError(f'Candidate row {index}: {reason}') from exc
    return list(documents.values()),sorted(candidates,key=lambda r:(r[1],r[2],r[3],r[0])),{
        'format':FORMAT,'candidate_input_sha256':sha(raw),'pdf_sha256':pdf_hash,
        'input_rows':len(rows),'indexed_rows':len(candidates),'exact_duplicates':duplicates}


def _readonly(path):
    path=Path(path).resolve(strict=True)
    connection=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    connection.row_factory=sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    connection.execute('PRAGMA trusted_schema=OFF')
    return connection


def _check(connection, *, allow_legacy=False):
    if connection.execute('PRAGMA application_id').fetchone()[0]!=APPLICATION_ID:
        raise BankIndexError('Not a BANK-01 offline index; production catalogs are not accepted')
    version=connection.execute('PRAGMA user_version').fetchone()[0]
    marker=connection.execute("SELECT value FROM bank_meta WHERE key='format'").fetchone()
    valid=marker is not None and ((version==VERSION and marker[0]==FORMAT) or
          (allow_legacy and version==1 and marker[0]==LEGACY_FORMAT))
    if not valid:
        raise BankIndexError('Unknown offline schema; rebuild v1 into schema v2 before search')


def document_id(pdf_sha256):
    if not isinstance(pdf_sha256,str) or re.fullmatch('[0-9a-f]{64}',pdf_sha256) is None:
        raise BankIndexError('Expected a full lowercase PDF SHA-256')
    return 'bank_doc_'+pdf_sha256


def evidence_id(doc_id,page_number,chunk_index):
    if not isinstance(doc_id,str) or re.fullmatch(r'bank_doc_[0-9a-f]{64}',doc_id) is None:
        raise BankIndexError('Invalid stable document ID')
    _integer(page_number,'page number',1)
    _integer(chunk_index,'chunk index')
    # Domain-separated, compact UTF-8 JSON; no paths, status or text in identity.
    return 'bank_ev_'+sha(canonical(['bank-evidence-id-v1',doc_id,page_number,chunk_index]).encode('utf-8'))


def content_checksum(row):
    provenance=json.loads(row['provenance_json'])
    payload={key:row[key] for key in ('document_id','document_title','document_date',
        'page_number','chunk_index','text','extraction_method','source_reference','page_count')}
    payload['source_file_sha256']=provenance['source_file_sha256']
    payload['ocr_line_indices']=provenance.get('ocr_line_indices')
    return sha(canonical(payload).encode('utf-8'))


def load_packet(packet):
    documents,candidates,metadata=_load_packet(packet)
    mapped_docs=[]
    mapping={}
    for old_id,title,day,pdf_hash,pages,path in documents:
        stable=document_id(pdf_hash)
        if stable in mapping.values():
            raise BankIndexError('Document ID collision or duplicate PDF alias')
        mapping[old_id]=stable
        mapped_docs.append((stable,title,day,pdf_hash,pages,path))
    doc_by_id={row[0]:row for row in mapped_docs}
    chunks=[]
    seen_ids={}
    for cid,old_id,page,chunk,text,method,qa,status,reference,raw_provenance in candidates:
        stable_doc=mapping[old_id]
        stable_ev=evidence_id(stable_doc,page,chunk)
        position=(stable_doc,page,chunk)
        if stable_ev in seen_ids and seen_ids[stable_ev]!=position:
            raise BankIndexError('Evidence ID hash collision')
        seen_ids[stable_ev]=position
        provenance=json.loads(raw_provenance)
        provenance['source_document_id']=old_id
        provenance['review_policy']='full rebuild invalidates all confirmations; PASS is not imported as reviewed'
        doc=doc_by_id[stable_doc]
        record=dict(document_id=stable_doc,document_title=doc[1],document_date=doc[2],
            page_number=page,chunk_index=chunk,text=text,extraction_method=method,page_count=doc[4],
            source_reference=reference,provenance_json=canonical(provenance))
        checksum=content_checksum(record)
        chunks.append((stable_ev,cid,stable_doc,page,chunk,text,method,qa,status,reference,
                       canonical(provenance),checksum))
    metadata=dict(metadata,format=FORMAT,schema_version=VERSION,id_algorithm='bank-evidence-id-v1')
    return mapped_docs,chunks,metadata


def _outside_git(path):
    for parent in (path.parent,*path.parent.parents):
        if (parent/'.git').exists():
            raise BankIndexError('Index output must be outside Git worktrees, including ancestor repositories')


def build_index(packet,output,*,rebuild=False):
    output=Path(output).resolve()
    _outside_git(output)
    output.parent.mkdir(parents=True,exist_ok=True)
    lock=output.with_name(output.name+'.build-lock')
    try:
        descriptor=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError as exc:
        raise BankIndexError('Another build owns the output lock') from exc
    os.close(descriptor)
    temporary=None
    try:
        previous=None
        if output.exists():
            if not rebuild:
                raise BankIndexError('Output already exists; use --rebuild for a full offline rebuild')
            with closing(_readonly(output)) as existing:
                _check(existing,allow_legacy=True)
            previous=output.stat()
            if any(Path(str(output)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
                raise BankIndexError('Offline output has active journal files')
        documents,candidates,metadata=load_packet(packet)
        fd,name=tempfile.mkstemp(prefix='.'+output.name+'.',dir=output.parent)
        os.close(fd)
        temporary=Path(name)
        with closing(sqlite3.connect(temporary)) as connection:
            connection.execute('PRAGMA foreign_keys=ON')
            try:
                connection.executescript(SCHEMA)
            except sqlite3.OperationalError as exc:
                if 'fts5' in str(exc).lower():
                    raise BankIndexError('This SQLite build does not provide FTS5') from exc
                raise
            connection.execute(f'PRAGMA application_id={APPLICATION_ID}')
            connection.execute(f'PRAGMA user_version={VERSION}')
            connection.executemany('INSERT INTO bank_documents VALUES (?,?,?,?,?,?)',documents)
            connection.executemany('INSERT INTO bank_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',candidates)
            connection.execute('INSERT INTO bank_chunks_fts(rowid,text) SELECT rowid,text FROM bank_chunks ORDER BY rowid')
            connection.executemany('INSERT INTO bank_meta VALUES (?,?)',[(k,canonical(v)) if k!='format' else (k,v) for k,v in sorted(metadata.items())])
            connection.commit()
            if connection.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise BankIndexError('SQLite integrity check failed')
            connection.execute("INSERT INTO bank_chunks_fts(bank_chunks_fts) VALUES ('integrity-check')")
            connection.commit()
        os.chmod(temporary,0o600)
        if previous:
            now=output.stat()
            if (now.st_ino,now.st_size,now.st_mtime_ns)!=(previous.st_ino,previous.st_size,previous.st_mtime_ns):
                raise BankIndexError('Output changed during build; refusing replacement')
            os.replace(temporary,output)
        else:
            # Atomic no-clobber publication; no delete/overwrite fallback.
            os.link(temporary,output)
            temporary.unlink()
        return metadata
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
        lock.unlink()


def match_expression(query,*,fts=False):
    """Validated FTS5 MATCH text (or None for an empty query); shared with accepted search."""
    if not isinstance(query,str) or len(query)>MAX_QUERY:
        raise SearchQueryError(f'Query must be text of at most {MAX_QUERY} characters')
    try:
        query.encode('utf-8',errors='strict')
    except UnicodeError as exc:
        raise SearchQueryError('Invalid Unicode query') from exc
    terms=re.findall(r'[^\W_]+',query,re.UNICODE)
    if len(terms)>32:
        raise SearchQueryError('Query has too many terms')
    if not query.strip() or (not fts and not terms):
        return None
    # Plain words are literal AND terms. Advanced FTS5 is opt-in, always a
    # bound MATCH parameter (never SQL). No Russian stemming is claimed.
    return query if fts else ' AND '.join('"'+term+'"' for term in terms)


# Agent search over a news text. AND over every exact word form never matched a real
# news title (0 candidates on Live), so the agent uses a few word prefixes and MATCH asks
# for any two of them; keyword_matches then rechecks two separate words. Words that occur in
# almost every CBR release are dropped: alone they would tie any news to any fragment.
MAX_KEYWORDS=12
KEYWORD_STOPWORDS=('банк банка банку банке россии российской российская федерации совет совета '
    'директоров заседание заседания председатель председателя года году году также который которые '
    'этого этом этой более может могут будет были было после января февраля марта апреля мая июня '
    'июля августа сентября октября ноября декабря').split()


# Inflection endings, longest first: «ставками», «ставки», «ставку» -> «ставк». Only the
# ending is cut, so every form of a word gets one prefix (review of PR #88).
WORD_ENDINGS=sorted(('ами ями ого его ому ему ыми ими ией иям иях ать ять еть ить ешь '
    'ах ях ов ев ей ой ий ый ая яя ое ее ую юю ом ем ам ям ые ие ых их ия ие ию ли ла ло ть '
    'а я о е и ы у ю ь й').split(),key=len,reverse=True)
MAX_STEM=6


def _stem(word):
    word=word.lower().replace('ё','е')
    for ending in WORD_ENDINGS:
        if word.endswith(ending) and len(word)-len(ending)>=3:
            word=word[:-len(ending)]
            break
    if len(word)>3 and word[-1] in 'аеиоуыэюяйь':  # «сохранили» -> «сохрани» -> «сохран»
        word=word[:-1]
    return word[:MAX_STEM]


_STOP_STEMS={_stem(word) for word in KEYWORD_STOPWORDS}


def keyword_query(query):
    """(FTS5 prefix OR expression, stems) for a free news text, or None when nothing is left."""
    if not isinstance(query,str) or len(query)>MAX_QUERY:
        raise SearchQueryError(f'Query must be text of at most {MAX_QUERY} characters')
    try:
        query.encode('utf-8',errors='strict')
    except UnicodeError as exc:
        raise SearchQueryError('Invalid Unicode query') from exc
    stems=[]
    for word in re.findall(r'[^\W\d_]+',query,re.UNICODE):
        stem=_stem(word)
        if len(word)<4 or stem in _STOP_STEMS or any(stem.startswith(kept) for kept in stems):
            continue
        # Nested prefixes («цен», «ценах») are one term: keep the shorter, it covers both.
        stems=[kept for kept in stems if not kept.startswith(stem)]+[stem]
        if len(stems)==MAX_KEYWORDS:
            break
    if not stems:
        return None
    if len(stems)==1:
        return '"'+stems[0]+'"*',stems
    # At least two different prefixes inside MATCH itself: fragments with one query word
    # never take the candidate slots of a fragment that has two (review of PR #88).
    return ' OR '.join('("'+stem+'"* AND ('+' OR '.join('"'+other+'"*' for other in stems[i+1:])+'))'
                       for i,stem in enumerate(stems[:-1])),stems


def keyword_matches(stems,text):
    """True when the text has enough of the query stems (two, or one for a one-word query).

    Each stem needs its own word of the text: one word never counts for two stems.
    """
    tokens={token.lower().replace('ё','е') for token in re.findall(r'[^\W_]+',str(text),re.UNICODE)}
    owner={}  # token -> stem, a bipartite matching grown by augmenting paths

    def assign(stem,seen):
        for token in tokens:
            if token.startswith(stem) and token not in seen:
                seen.add(token)
                if token not in owner or assign(owner[token],seen):
                    owner[token]=stem
                    return True
        return False

    stems=list(dict.fromkeys(stems))
    found=sum(1 for stem in stems if assign(stem,set()))
    return found>=min(2,len(stems))


class OfflineBankSearch:
    """Opens a standalone index mode=ro per operation, never a production resolver."""
    def __init__(self,path):
        self.path=Path(path).resolve()
        with closing(_readonly(self.path)) as connection:
            _check(connection)

    def search(self,query,*,limit=5,fts=False,public_methods_only=False):
        if type(limit) is not int or not 1<=limit<=MAX_LIMIT:
            raise SearchQueryError(f'Limit must be 1..{MAX_LIMIT}')
        expression=match_expression(query,fts=fts)
        if expression is None:
            return []
        return self._run(expression,limit,public_methods_only)

    def search_keywords(self,query,*,limit=5,public_methods_only=False):
        """Agent search over a free news text: (hits, stems) from keyword_query; stems are letters only."""
        if type(limit) is not int or not 1<=limit<=MAX_LIMIT:
            raise SearchQueryError(f'Limit must be 1..{MAX_LIMIT}')
        keywords=keyword_query(query)
        if keywords is None:
            return [],[]
        expression,stems=keywords
        return self._run(expression,limit,public_methods_only),stems

    def _run(self,expression,limit,public_methods_only):
        with closing(_readonly(self.path)) as connection:
            _check(connection)
            steps=0
            def bounded():
                nonlocal steps
                steps+=1
                return steps>1000
            connection.set_progress_handler(bounded,1000)
            try:
                result=connection.execute('''SELECT c.*,d.document_title,d.document_date,d.pdf_sha256,d.source_path,
                    bm25(bank_chunks_fts) AS rank,
                    snippet(bank_chunks_fts,0,'[',']',' … ',24) AS snippet
                    FROM bank_chunks_fts JOIN bank_chunks c ON c.rowid=bank_chunks_fts.rowid
                    JOIN bank_documents d ON d.document_id=c.document_id
                    WHERE bank_chunks_fts MATCH ? AND c.review_status='unreviewed'
                    AND (?=0 OR c.extraction_method IN ('ocr','text_layer'))
                    ORDER BY rank,d.document_id,c.page_number,c.chunk_index,c.candidate_id LIMIT ?''',(expression,int(public_methods_only),limit)).fetchall()
            except sqlite3.OperationalError as exc:
                raise SearchQueryError('Invalid or over-budget FTS5 expression') from exc
        return [dict(row,source_kind='bank_pdf',export_exclusion_reason=(
            'manual_transcription_not_in_BankEvidence' if row['extraction_method']=='manual_transcription' else None))
            for row in result]

    def snapshot(self):
        with closing(_readonly(self.path)) as connection:
            _check(connection)
            return {table:[dict(row) for row in connection.execute(f'SELECT * FROM {table} ORDER BY 1')]
                    for table in ('bank_meta','bank_documents','bank_chunks')}
