"""Orchestrator graph v1 + Document Ingestion Agent for one document (Step 1.8a, ADR-0028).

    START -> gate -> read_pages -> extract -> human_review (interrupt) -> END
               |         |            |
            blocked      +--failure---+--> manual_entry (interrupt) -> END

* `gate` - supervisor hard block (BS §7.3(1), §5.1): no page is read unless the task is in a
  processing state, which needs a recorded advance or a confirmed engagement. The state is read
  through a port from the system of record, never taken from the caller.
* `read_pages` - OCR, retried once. Words go to an artefact store; the checkpoint keeps a key.
* `extract` - model proposal through the Model Gateway (document fenced as data), then code finds
  each value on the page, parses it and checks the arithmetic.
* Unreadable pages, invalid model output or an exhausted budget lead to manual entry by a person,
  and the document becomes a golden-set candidate (BS §8.5). Provider outages are raised: the
  checkpoint keeps the finished steps and `retry()` continues from there.
* EVERY document stops for a person (BS §8.8). The graph has no path that accepts on its own and
  no tool that reaches the ledger.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt

from azinco_worker.gateway import (
    BudgetExceededError,
    ModelGateway,
    ModelRequest,
    OutputValidationError,
)
from azinco_worker.ingestion.evidence import KIND_OF, canonical
from azinco_worker.ingestion.extract import build_fields, check_arithmetic
from azinco_worker.ingestion.model import (
    HEADER_FIELDS,
    LINE_PATH,
    Correction,
    ExtractedField,
    Extraction,
    ExtractionDecision,
    ExtractionProposal,
)
from azinco_worker.ocr.engines import OcrEngine, OcrError
from azinco_worker.ocr.model import OcrResult, Word

EXTRACT_TASK = "ingest.extract"
# Bump EXTRACT_PROMPT_VERSION whenever the instructions change: golden-set reports record it.
EXTRACT_PROMPT_VERSION = "ingest-extract-v1"
EXTRACT_INSTRUCTIONS = (
    "Classify the document and copy its header fields and line items. Copy every value exactly "
    "as printed, character by character; do not reformat, translate, add up or correct anything. "
    "Leave out a field that is not printed. Give a confidence from 0 to 1 for each item."
)
OCR_ATTEMPTS = 2
# Must equal PROCESSING_STATES in services/api/azinco_api/tasks/states.py (checked by a test).
PROCESSING_STATES = frozenset({"in_escrow"})

Status = Literal["blocked", "reading", "awaiting_review", "manual_entry", "accepted", "rejected"]
Graph = CompiledStateGraph[Any, Any, Any, Any]


@dataclass(frozen=True, slots=True)
class DocumentPages:
    """A document that passed the virus scan, as page images."""

    sha256: str
    pages: tuple[bytes, ...]


class TaskStates(Protocol):
    def state_of(self, tenant_id: uuid.UUID, task_id: uuid.UUID) -> str | None: ...


class DocumentSource(Protocol):
    def load(
        self, tenant_id: uuid.UUID, task_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentPages:
        """Return the pages, or raise `DocumentUnavailableError` (other tenant, not clean)."""
        ...


class ArtefactStore(Protocol):
    def put(self, tenant_id: uuid.UUID, key: str, data: str) -> None: ...

    def get(self, tenant_id: uuid.UUID, key: str) -> str: ...


class DocumentUnavailableError(RuntimeError):
    pass


class NotAwaitingDecisionError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class IngestionEvent:
    """For the audit trail: identifiers and outcomes only, never document text or values."""

    kind: str
    tenant_id: str
    task_id: str
    document_id: str
    detail: Mapping[str, object]


@dataclass(frozen=True)
class IngestionTools:
    """Everything this agent may touch (least privilege, BS §8.3)."""

    gateway: ModelGateway
    engine: OcrEngine
    tasks: TaskStates
    documents: DocumentSource
    artefacts: ArtefactStore
    on_event: Callable[[IngestionEvent], None] | None = None


class IngestionState(TypedDict, total=False):
    tenant_id: str
    task_id: str
    document_id: str
    document_sha256: str
    ocr_key: str
    status: Status
    failure: str
    golden_candidate: bool
    extraction: dict[str, Any]
    decision: dict[str, Any]


def extraction_request(text: str) -> ModelRequest:
    return ModelRequest(
        agent="document_ingestion",
        task=EXTRACT_TASK,
        instructions=EXTRACT_INSTRUCTIONS,
        untrusted_document=text,
        max_output_tokens=8000,
    )


def idempotency_key(tenant_id: str, document_id: str, document_sha256: str, engine: str) -> str:
    raw = "\x1f".join((tenant_id, document_id, document_sha256, engine, EXTRACT_PROMPT_VERSION))
    return hashlib.sha256(raw.encode()).hexdigest()


def read_document(engine: OcrEngine, pages: Sequence[bytes]) -> OcrResult:
    """OCR every page and join the results, numbering pages from 1."""
    if not pages:
        raise OcrError("the document has no pages")
    results = [engine.recognize(p) for p in pages]
    words: list[Word] = []
    for number, result in enumerate(results, start=1):
        words += [w.model_copy(update={"page": number}) for w in result.words]
    if not words:
        raise OcrError("no text found on any page")
    return OcrResult(
        engine_id=results[0].engine_id,
        engine_version=results[0].engine_version,
        text="\n".join(r.text for r in results),
        words=tuple(words),
        pages=len(results),
        # Alternative readings describe one page; they are comparable only for single-page files.
        alternatives=results[0].alternatives if len(results) == 1 else (),
    )


def apply_corrections(
    fields: Sequence[ExtractedField], corrections: Sequence[Correction]
) -> tuple[ExtractedField, ...]:
    """Reviewer values replace machine values, parsed by the same code. The box is kept if known."""
    merged = {f.path: f for f in fields}
    for c in corrections:
        name = m[2] if (m := LINE_PATH.match(c.path)) else c.path
        kind = KIND_OF[name]
        value = canonical(kind, c.value)
        if value is None:
            raise ValueError(f"{c.path}: {c.value!r} is not a valid {kind}")
        old = merged.get(c.path)
        merged[c.path] = ExtractedField(
            path=c.path,
            value=c.value.strip() if kind == "name" else value,
            reading="human",
            confidence=None,
            source_text=old.source_text if old else None,
            page=old.page if old else None,
            bbox=old.bbox if old else None,
        )
    return tuple(merged.values())


def build_ingestion_graph(
    tools: IngestionTools, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> Graph:
    def emit(state: IngestionState, kind: str, **detail: object) -> None:
        if tools.on_event is not None:
            tools.on_event(
                IngestionEvent(
                    kind, state["tenant_id"], state["task_id"], state["document_id"], detail
                )
            )

    def ids(state: IngestionState) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
        return (
            uuid.UUID(state["tenant_id"]),
            uuid.UUID(state["task_id"]),
            uuid.UUID(state["document_id"]),
        )

    def fail(state: IngestionState, reason: str) -> IngestionState:
        emit(state, "ingestion.manual_entry_required", reason=reason)
        return {"status": "manual_entry", "failure": reason, "golden_candidate": True}

    def gate(state: IngestionState) -> IngestionState:
        tenant, task, _ = ids(state)
        current = tools.tasks.state_of(tenant, task)
        if current not in PROCESSING_STATES:
            reason = f"task state is {current or 'unknown'}"
            emit(state, "ingestion.blocked", reason=reason)
            return {"status": "blocked", "failure": reason}
        return {"status": "reading", "failure": ""}

    def read_pages(state: IngestionState) -> IngestionState:
        tenant, task, document = ids(state)
        doc = tools.documents.load(tenant, task, document)
        result: OcrResult | None = None
        for _ in range(OCR_ATTEMPTS):
            try:
                result = read_document(tools.engine, doc.pages)
                break
            except OcrError:
                continue
        if result is None:
            return {"document_sha256": doc.sha256, **fail(state, "ocr_failed")}
        engine = f"{result.engine_id}@{result.engine_version}"
        key = "ocr/" + idempotency_key(str(tenant), str(document), doc.sha256, engine)
        tools.artefacts.put(tenant, key, result.model_dump_json())
        emit(state, "ingestion.pages_read", pages=result.pages, engine=engine)
        return {"document_sha256": doc.sha256, "ocr_key": key}

    def extract(state: IngestionState) -> IngestionState:
        tenant, _, document = ids(state)
        ocr = OcrResult.model_validate_json(tools.artefacts.get(tenant, state["ocr_key"]))
        try:
            reply = tools.gateway.complete(extraction_request(ocr.text), ExtractionProposal)
        except OutputValidationError:
            return fail(state, "model_output_invalid")
        except BudgetExceededError:
            return fail(state, "budget_exceeded")
        fields, flags = build_fields(ocr, reply.output)
        extraction = Extraction(
            idempotency_key=idempotency_key(
                str(tenant),
                str(document),
                state["document_sha256"],
                f"{ocr.engine_id}@{ocr.engine_version}",
            ),
            document_id=document,
            document_sha256=state["document_sha256"],
            engine_id=ocr.engine_id,
            engine_version=ocr.engine_version,
            model=reply.record.model,
            prompt_version=EXTRACT_PROMPT_VERSION,
            model_call_id=reply.record.call_id,
            pages=ocr.pages,
            doc_type=reply.output.doc_type,
            doc_type_confidence=reply.output.doc_type_confidence,
            fields=fields,
            flags=flags,
        )
        emit(
            state,
            "ingestion.extracted",
            key=extraction.idempotency_key,
            model=extraction.model,
            fields=len(fields),
            flags=sorted({f.code for f in flags}),
        )
        return {"extraction": extraction.model_dump(mode="json"), "status": "awaiting_review"}

    def human_review(state: IngestionState) -> IngestionState:
        decision = ExtractionDecision.model_validate(
            interrupt(
                {
                    "kind": "extraction_review",
                    "document_id": state["document_id"],
                    "extraction": state["extraction"],
                }
            )
        )
        return _decided(state, decision)

    def manual_entry(state: IngestionState) -> IngestionState:
        decision = ExtractionDecision.model_validate(
            interrupt(
                {
                    "kind": "manual_entry",
                    "document_id": state["document_id"],
                    "reason": state["failure"],
                }
            )
        )
        return _decided(state, decision)

    def _decided(state: IngestionState, decision: ExtractionDecision) -> IngestionState:
        update = resolve(state, decision)
        emit(
            state,
            f"ingestion.{update['status']}",
            reviewer_id=str(decision.reviewer_id),
            corrected=[c.path for c in decision.corrections],
        )
        return update

    def after_gate(state: IngestionState) -> str:
        return END if state.get("status") == "blocked" else "read_pages"

    def after_read(state: IngestionState) -> str:
        return "manual_entry" if state.get("status") == "manual_entry" else "extract"

    def after_extract(state: IngestionState) -> str:
        return "manual_entry" if state.get("status") == "manual_entry" else "human_review"

    g = StateGraph(IngestionState)
    g.add_node("gate", gate)
    g.add_node("read_pages", read_pages)
    g.add_node("extract", extract)
    g.add_node("human_review", human_review)
    g.add_node("manual_entry", manual_entry)
    g.add_edge(START, "gate")
    g.add_conditional_edges("gate", after_gate, ["read_pages", END])
    g.add_conditional_edges("read_pages", after_read, ["extract", "manual_entry"])
    g.add_conditional_edges("extract", after_extract, ["human_review", "manual_entry"])
    g.add_edge("human_review", END)
    g.add_edge("manual_entry", END)
    return g.compile(checkpointer=checkpointer)


_ARITHMETIC: frozenset[str] = frozenset(
    {"line_arithmetic", "totals_mismatch", "totals_not_checked"}
)


def _require_header(fields: Sequence[ExtractedField]) -> None:
    missing = sorted(set(HEADER_FIELDS) - {f.path for f in fields})
    if missing:
        raise ValueError(f"cannot accept: no value for {', '.join(missing)}")


def resolve(state: IngestionState, decision: ExtractionDecision) -> IngestionState:
    """The state after a person's decision. Pure; raises ValueError if it cannot be applied."""
    update: IngestionState = {"decision": decision.model_dump(mode="json"), "status": "rejected"}
    if decision.decision == "reject":
        return update
    update["status"] = "accepted"
    if "extraction" not in state:  # manual entry: every value comes from the person
        fields = apply_corrections((), decision.corrections)
        _require_header(fields)
        update["extraction"] = {
            "document_id": state["document_id"],
            "document_sha256": state["document_sha256"],
            "fields": [f.model_dump(mode="json") for f in fields],
            "flags": [f.model_dump(mode="json") for f in check_arithmetic(fields)],
        }
        return update
    extraction = Extraction.model_validate(state["extraction"])
    fields = apply_corrections(extraction.fields, decision.corrections)
    _require_header(fields)
    # Recompute the arithmetic flags on the accepted values; keep the other flags.
    kept = [f for f in extraction.flags if f.code not in _ARITHMETIC]
    final = extraction.model_copy(
        update={"fields": fields, "flags": (*kept, *check_arithmetic(fields))}
    )
    update["extraction"] = final.model_dump(mode="json")
    return update


def config_for(tenant_id: uuid.UUID, task_id: uuid.UUID, document_id: uuid.UUID) -> RunnableConfig:
    """Tenant-prefixed checkpoint thread, one per document (ADR-0002)."""
    return {"configurable": {"thread_id": f"{tenant_id}:{task_id}:{document_id}"}}


def start_ingestion(
    graph: Graph, *, tenant_id: uuid.UUID, task_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any]:
    """Start the run. Repeating the call changes nothing once the run has passed the gate.

    A run that stopped at the gate (for example, advance not yet paid) starts again from the gate.
    """
    config = config_for(tenant_id, task_id, document_id)
    if graph.checkpointer:
        known = graph.get_state(config).values
        if known and known.get("status") != "blocked":
            return dict(known)
    state: IngestionState = {
        "tenant_id": str(tenant_id),
        "task_id": str(task_id),
        "document_id": str(document_id),
    }
    result: dict[str, Any] = graph.invoke(state, config)
    return result


def retry(
    graph: Graph, *, tenant_id: uuid.UUID, task_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any]:
    """Continue from the last checkpoint after a crash or a provider outage."""
    result: dict[str, Any] = graph.invoke(None, config_for(tenant_id, task_id, document_id))
    return result


def decide(
    graph: Graph,
    *,
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    document_id: uuid.UUID,
    decision: ExtractionDecision,
) -> dict[str, Any]:
    """Apply a reviewer's decision to a run that is waiting for one.

    The decision is checked first, outside the graph, so one that cannot be applied leaves the run
    waiting and unchanged.
    """
    config = config_for(tenant_id, task_id, document_id)
    snapshot = graph.get_state(config)
    if snapshot.next not in (("human_review",), ("manual_entry",)):
        raise NotAwaitingDecisionError("this document is not waiting for a decision")
    resolve(cast(IngestionState, snapshot.values), decision)
    command: Command[Any] = Command(resume=decision.model_dump(mode="json"))
    result: dict[str, Any] = graph.invoke(command, config)
    return result
