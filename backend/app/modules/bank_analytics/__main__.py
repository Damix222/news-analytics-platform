"""Offline CLI: build a private index or search it without HTTP/LLM access."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .offline import BankIndexError, OfflineBankSearch, build_index


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    build=commands.add_parser('build',help='Validate QA packet and atomically create a private index')
    build.add_argument('--packet',type=Path,required=True,help='Private directory with qa_candidates.json/source_manifest.json/PDF/OCR')
    build.add_argument('--output',type=Path,required=True,help='Separate index outside every Git worktree')
    build.add_argument('--rebuild',action='store_true')
    search=commands.add_parser('search',help='Read-only candidate search, not a reviewed evidence resolver')
    search.add_argument('query')
    search.add_argument('--index',type=Path,required=True)
    search.add_argument('--limit',type=int,default=5)
    search.add_argument('--fts',action='store_true',help='Advanced FTS5 syntax, e.g. ключев* AND ставк*')
    search.add_argument('--json',action='store_true')
    search.add_argument('--include-text',action='store_true',help='Explicitly include full matched private text in JSON')
    export=commands.add_parser('export',help='New private SQLite/JSONL/manifest transfer package')
    export.add_argument('--index',type=Path,required=True)
    export.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        if args.command=='build':
            print(json.dumps(build_index(args.packet,args.output,rebuild=args.rebuild),ensure_ascii=False,indent=2))
        elif args.command=='export':
            from .export import export_package
            manifest=export_package(args.index,args.output_dir)
            print(json.dumps({'schema_version':manifest['schema_version'],'chunks':manifest['chunks'],
                'exported_bank_evidence':manifest['exported_bank_evidence']},ensure_ascii=False))
        else:
            rows=OfflineBankSearch(args.index).search(args.query,limit=args.limit,fts=args.fts)
            if args.json:
                if not args.include_text:
                    rows=[{key:value for key,value in row.items() if key not in ('text','provenance_json')} for row in rows]
                print(json.dumps(rows,ensure_ascii=False,indent=2))
            else:
                print(f'Results: {len(rows)}; unreviewed candidates only (not confirmed bank evidence)')
                for row in rows:
                    print(f"{row['evidence_id']} | candidate {row['candidate_id']} | {row['document_title']} | {row['document_date']} | page {row['page_number']} | chunk {row['chunk_index']} | {row['review_status']}")
                    print(row['snippet'])
                    print('Private source: '+row['source_path']+f"#page={row['page_number']}")
        return 0
    except (BankIndexError,OSError,sqlite3.Error) as exc:
        # Do not echo SQL, query/corpus text or arbitrary parser exceptions.
        message=str(exc) if isinstance(exc,BankIndexError) else 'Private file/index operation failed'
        print('BANK-01: '+message,file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
