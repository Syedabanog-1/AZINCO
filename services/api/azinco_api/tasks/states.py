"""The task and payment state machine (Base Standard §4.3; ADR-0026).

This table is the single source of truth in code. Migration 0020 loads the same pairs into
`app.task_transitions`, and a trigger refuses any change of state not listed there for the task's
payment model; `tests/test_task_states_unit.py` checks that the two agree.

Who may make each move is part of the table too. `payment` moves are made only by a recorded
payment (Step 1.6); until then the database refuses them, so no work can start before the advance
(Base Standard §5.1) and no deliverable can be released before the balance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

State = Literal[
    "draft",
    "pending_advance",
    "engagement_confirmed",
    "in_escrow",
    "awaiting_client_info",
    "in_review",
    "pending_balance_approval",
    "pending_payment",
    "completed_settled",
    "disputed",
    "cancelled",
    "closed",
    "archived",
]
Actor = Literal["client_owner", "staff", "reviewer_licensed", "platform_admin", "quote", "payment"]
Model = Literal["advance_balance", "pay_on_completion", "retainer"]

STATES: tuple[State, ...] = (
    "draft",
    "pending_advance",
    "engagement_confirmed",
    "in_escrow",
    "awaiting_client_info",
    "in_review",
    "pending_balance_approval",
    "pending_payment",
    "completed_settled",
    "disputed",
    "cancelled",
    "closed",
    "archived",
)
MODELS: tuple[Model, ...] = ("advance_balance", "pay_on_completion", "retainer")

# Client-facing names (Base Standard §4.3). "In Escrow (Work Active)" is a task status, not a
# statement about where the money is (§5.3, Option A); the screens add that disclosure.
LABELS: dict[str, str] = {
    "draft": "Draft",
    "pending_advance": "Pending Advance",
    "engagement_confirmed": "Engagement Confirmed",
    "in_escrow": "In Escrow (Work Active)",
    "awaiting_client_info": "Awaiting Client Info",
    "in_review": "In Review",
    "pending_balance_approval": "Pending Balance Approval",
    "pending_payment": "Pending Payment",
    "completed_settled": "Completed & Settled",
    "disputed": "Disputed",
    "cancelled": "Cancelled",
    "closed": "Closed",
    "archived": "Archived",
}

ADVANCE: frozenset[Model] = frozenset({"advance_balance", "retainer"})
ON_COMPLETION: frozenset[Model] = frozenset({"pay_on_completion"})
ALL: frozenset[Model] = frozenset(MODELS)


@dataclass(frozen=True)
class Transition:
    source: State
    target: State
    models: frozenset[Model]
    actor: Actor
    reason_required: bool
    label: str


# Base Standard §4.3, with the pay-on-completion variant (Pending Advance -> Engagement Confirmed,
# Pending Balance Approval -> Pending Payment). Retainer follows the advance path until the
# retainer cycle is specified (GAP-PAY-03).
TRANSITIONS: tuple[Transition, ...] = (
    Transition("draft", "pending_advance", ADVANCE, "quote", False, "Quote accepted"),
    Transition("draft", "engagement_confirmed", ON_COMPLETION, "quote", False, "Quote accepted"),
    Transition("draft", "cancelled", ALL, "client_owner", True, "Cancel the task"),
    Transition("pending_advance", "in_escrow", ADVANCE, "payment", False, "Advance received"),
    Transition("pending_advance", "cancelled", ADVANCE, "client_owner", True, "Cancel the task"),
    Transition("engagement_confirmed", "in_escrow", ON_COMPLETION, "staff", False, "Start work"),
    Transition(
        "engagement_confirmed", "cancelled", ON_COMPLETION, "client_owner", True, "Cancel the task"
    ),
    Transition(
        "in_escrow", "awaiting_client_info", ALL, "staff", True, "Pause: waiting for the client"
    ),
    Transition("in_escrow", "in_review", ALL, "staff", False, "Send to the Reviewer of Record"),
    Transition("in_escrow", "disputed", ALL, "client_owner", True, "Raise a dispute"),
    Transition("awaiting_client_info", "in_escrow", ALL, "staff", False, "Resume work"),
    Transition(
        "in_review", "pending_balance_approval", ADVANCE, "reviewer_licensed", False, "Approve work"
    ),
    Transition(
        "in_review", "pending_payment", ON_COMPLETION, "reviewer_licensed", False, "Approve work"
    ),
    Transition("in_review", "in_escrow", ALL, "reviewer_licensed", True, "Send back for rework"),
    Transition(
        "pending_balance_approval", "completed_settled", ADVANCE, "payment", False, "Balance paid"
    ),
    Transition("pending_balance_approval", "disputed", ADVANCE, "client_owner", True, "Dispute"),
    Transition(
        "pending_payment", "completed_settled", ON_COMPLETION, "payment", False, "Payment received"
    ),
    Transition("pending_payment", "disputed", ON_COMPLETION, "client_owner", True, "Dispute"),
    Transition("completed_settled", "archived", ALL, "platform_admin", False, "Archive"),
    Transition("disputed", "closed", ALL, "platform_admin", True, "Close the dispute"),
    Transition("cancelled", "closed", ALL, "platform_admin", True, "Close"),
)

# States in which the agents may process the task's documents (Base Standard §5.1, PI §5.12).
PROCESSING_STATES: frozenset[str] = frozenset({"in_escrow"})
# States in which the client may ask for more scope (§9.4).
CHANGE_REQUEST_STATES: frozenset[str] = frozenset(
    {"pending_advance", "engagement_confirmed", "in_escrow", "awaiting_client_info", "in_review"}
)
# A task in these states still counts against a pay-on-completion credit limit.
OPEN_STATES: frozenset[str] = frozenset(
    set(STATES) - {"draft", "completed_settled", "cancelled", "closed", "archived"}
)


def find(source: str, target: str, model: str) -> Transition | None:
    for t in TRANSITIONS:
        if t.source == source and t.target == target and model in t.models:
            return t
    return None


def allowed_from(source: str, model: str) -> list[Transition]:
    return [t for t in TRANSITIONS if t.source == source and model in t.models]


def reachable(model: str) -> set[str]:
    """Every state a task under `model` can reach from draft."""
    seen = {"draft"}
    todo = ["draft"]
    while todo:
        s = todo.pop()
        for t in allowed_from(s, model):
            if t.target not in seen:
                seen.add(t.target)
                todo.append(t.target)
    return seen
