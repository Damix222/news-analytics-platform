from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import get_bank_source, get_current_actor
from app.contracts import ActorContext, ErrorResponse
from app.contracts.bank import BankEvidence
from app.modules.analyses.bank_source import AcceptedBankSource, ConfiguredBankSource
from app.modules.analyses.tools import SourceUnavailable

router = APIRouter(tags=["bank"], responses={
    status: {"model": ErrorResponse} for status in (401, 404, 503)
})


@router.get("/bank/evidence/{evidence_id}", response_model=BankEvidence)
def get_bank_evidence(
    evidence_id: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    source: Annotated[ConfiguredBankSource | AcceptedBankSource, Depends(get_bank_source)],
) -> BankEvidence:
    # Same check the agent uses: reviewed only for registry-accepted fragments, effective text.
    try:
        evidence = source.check_evidence(evidence_id)
    except SourceUnavailable:
        raise HTTPException(status_code=503) from None
    # Unreviewed OCR stays internal to the agent's search; only accepted text leaves the server.
    if evidence is None or evidence["review_status"] != "reviewed":
        raise HTTPException(status_code=404)
    return BankEvidence.model_validate(evidence)
