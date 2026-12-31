"""Invented BANK-01 packet and index for Docker smoke; no real bank text or PDF."""

import json

from app.modules.bank_analytics import offline as bank

# Fabricated observations, never actual OCR or real bank facts.
LINES = ("23 октября 2026 г.", "Синтетическая ключевая ставка для теста.",
         "Синтетическая ключевая ставка и кредит.", "Синтетический транспорт и сталь.")


def _dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")


def make_bank_index(directory):
    """Build ``directory/bank_search.sqlite``; requires requirements-bank-offline.txt."""
    from pypdf import PdfWriter

    packet = directory / "synthetic-packet"
    packet.mkdir(parents=True)
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    with (packet / "synthetic.pdf").open("wb") as stream:
        writer.write(stream)
    _dump(packet / "synthetic-ocr.json", {"lines": [{"text": text} for text in LINES]})
    _dump(packet / "qa_candidates.json", [dict(
        candidate_id=f"synthetic-{i}", document_id="synthetic-doc",
        document_title="Искусственный QA документ", document_date="2026-10-23",
        page_number=1, chunk_index=i, extracted_text=LINES[i + 1], extraction_method="ocr",
        verification="PENDING", reviewed_by=None, source_reference="synthetic.pdf#page=1",
        source_extraction="synthetic-ocr.json", ocr_line_indices=[i + 1]) for i in range(3)])
    _dump(packet / "source_manifest.json", {
        "pdf": {"name": "synthetic.pdf", "page_count": 1,
                "sha256": bank.sha((packet / "synthetic.pdf").read_bytes())},
        "ocr": {"name": "synthetic-ocr.json",
                "sha256": bank.sha((packet / "synthetic-ocr.json").read_bytes())}})
    output = directory / "bank_search.sqlite"
    bank.build_index(packet, output)
    return output


def make_accepted_bundle(directory):
    """Synthetic BANK-ACCEPT-01 inputs: one QA PASS approved through the real CLI code.

    Returns (index, acceptance folder with human_review.json + accepted_registry.json,
    PDF folder, registry SHA-256). Fabricated decisions only.
    """
    from datetime import datetime, timezone
    from app.modules.bank_analytics.accept import record
    from app.modules.bank_analytics.human_review import HumanReviewStore

    index = make_bank_index(directory)
    packet = directory / "synthetic-packet"
    store = HumanReviewStore(index, packet, directory / "bank-accept")
    state = store.state()
    row = state["candidates"][0]
    store.save(dict(evidence_id=row["evidence_id"], content_sha256=row["content_sha256"],
                    source_snapshot=state["source_snapshot"], expected_revision=state["revision"],
                    status="PASS", reviewer="Synthetic reviewer", human_attestation=True,
                    comment="", corrected_text=row["effective_text"]))
    registry = store.root / "accepted_registry.json"
    digest = record("approve", registry=registry, index=index, journal=store.path, pdf_dir=packet,
                    evidence_id=row["evidence_id"], approver="Synthetic acceptor", confirmed=True,
                    now=datetime(2026, 10, 25, tzinfo=timezone.utc))
    return index, store.root, packet, digest
