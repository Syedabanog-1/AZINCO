"""Reviewer actions beyond approve/reject: edit, ask client, escalate (BS §7.5, HITL-03/04).

Real Ledger Service in-process against PostgreSQL (see `test_review_api.py` for the set-up).
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from tests.review_support import REVIEW_MARKS, World, _base, _licence, _officer, _post, _reviewer
from tests.test_onboarding import _csrf
from tests.test_opening_balances_api import OPENING, _ready, _upload

pytestmark = REVIEW_MARKS

EDITED: list[dict[str, Any]] = [
    {"account_code": "11003", "debit": "500000", "from_line": 1},
    {"account_code": "11001", "debit": "25000", "from_line": 2},
    {"account_code": "21001", "credit": "120000", "from_line": 3, "memo": "Per supplier statement"},
    {"account_code": "31001", "credit": "400000", "from_line": 4},
    {"account_code": "41001", "credit": "5000", "memo": "Sales cut-off adjustment"},
]


def _edit(c: TestClient, base: str, jid: str, lines: list[dict[str, Any]], reason: str) -> Any:
    return _post(c, f"{base}/journals/{jid}/edit", {"reason": reason, "lines": lines})


def test_reviewer_edits_a_draft_and_posts_the_revision(world: World) -> None:
    owner, rev = world.owner, world.reviewer
    tenant_id = _ready(owner)
    upload = _upload(owner, tenant_id).json()
    old = upload["journal_id"]
    _reviewer(rev, tenant_id)
    base = _base(tenant_id)

    accounts = rev.get(f"{base}/accounts").json()["accounts"]
    codes = {a["code"]: a for a in accounts}
    assert len(accounts) == 52 and codes["41001"]["account_class"] == "revenue"
    assert owner.get(f"{base}/accounts").status_code == 200  # the client may read its chart

    # Checked in code; every problem listed; nothing changes.
    bad: list[dict[str, Any]] = [
        {"account_code": "11003", "debit": "100"},
        {"account_code": "99999", "credit": "100"},
        {"account_code": "21001", "debit": "5", "credit": "5"},
        {"account_code": "31001", "credit": "100", "from_line": 99},
    ]
    r = _edit(rev, base, old, bad, "Testing the checks")
    assert r.status_code == 422 and r.json()["code"] == "invalid_edit"
    messages = " | ".join(e["message"] for e in r.json()["errors"])
    assert "no active account 99999" in messages and "exactly one" in messages
    assert "line 99 is not in the draft" in messages
    unbalanced = [*EDITED[:-1]]
    r = _edit(rev, base, old, unbalanced, "Unbalanced")
    assert r.status_code == 422 and "differ by 5000.0000" in r.json()["errors"][0]["message"]
    assert rev.get(f"{base}/journals").json()["journals"][0]["id"] == old

    r = _edit(rev, base, old, EDITED, "Creditors agreed to supplier statements")
    assert r.status_code == 201, r.text
    new = r.json()["journal_id"]
    assert r.json()["replaces_journal_id"] == old and r.json()["total_debit"] == "525000.0000"

    queue = rev.get(f"{base}/journals").json()
    assert [j["id"] for j in queue["journals"]] == [new]
    old_detail = rev.get(f"{base}/journals/{old}").json()
    assert old_detail["journal"]["status"] == "discarded"
    assert old_detail["revision"]["replaced_by_journal_id"] == new

    detail = rev.get(f"{base}/journals/{new}").json()
    assert detail["revision"]["replaces_journal_id"] == old
    assert detail["revision"]["reason"] == "Creditors agreed to supplier statements"
    assert detail["journal"]["description"].endswith("(revised by reviewer)")
    evidence = [(x["evidence_type"], x["document_id"]) for x in detail["lines"]]
    assert evidence[:4] == [("opening", upload["upload_id"])] * 4  # kept from the source lines
    assert evidence[4] == ("manual_with_approval", None)  # new line: covered by the approval
    assert detail["lines"][2]["memo"] == "Per supplier statement"
    assert detail["evidence"][0]["document_id"] == upload["upload_id"]

    # The client's view follows the revision.
    mine = owner.get(f"/api/v1/onboarding/opening-balances?tenant_id={tenant_id}").json()
    assert mine["journal"]["id"] == new

    # Old drafts cannot be edited again; the revision is approved and posted normally.
    assert _edit(rev, base, old, EDITED, "again").status_code == 409
    _officer(world.officer)
    _licence(rev, world.officer, "PK")
    assert (
        _post(rev, f"{base}/periods", {"start_date": OPENING, "end_date": "2027-06-30"}).status_code
        == 201
    )
    r = _post(rev, f"{base}/journals/{new}/approve")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "posted"
    assert _edit(rev, base, new, EDITED, "after posting").status_code == 409


def test_ask_client_and_escalate_block_approval_until_closed(world: World) -> None:
    owner, rev = world.owner, world.reviewer
    tenant_id = _ready(owner)
    jid = _upload(owner, tenant_id).json()["journal_id"]
    _reviewer(rev, tenant_id)
    base = _base(tenant_id)

    q = _post(
        rev,
        f"{base}/journals/{jid}/ask-client",
        {"message": "Please send the June bank statement."},
    )
    assert q.status_code == 201 and q.json()["status"] == "open"
    esc = _post(
        rev, f"{base}/journals/{jid}/escalate", {"message": "Capital differs from the deed."}
    )
    assert esc.status_code == 201
    r = _post(rev, f"{base}/journals/{jid}/approve")
    assert (
        r.status_code == 409
        and r.json()["code"] == "open_queries"
        and "2 question" in r.json()["detail"]
    )
    assert rev.get(f"{base}/journals").json()["journals"][0]["open_queries"] == 2

    # An edit carries open queries to the new draft.
    new = _edit(rev, base, jid, EDITED, "Creditors agreed").json()["journal_id"]
    detail = rev.get(f"{base}/journals/{new}").json()
    assert {x["id"] for x in detail["queries"]} == {q.json()["id"], esc.json()["id"]}

    # The client sees only its question (never the escalation) and answers it once.
    mine = owner.get(f"/api/v1/tenants/{tenant_id}/questions").json()
    assert mine["count"] == 1 and mine["questions"][0]["question"].startswith("Please send")
    qid = mine["questions"][0]["id"]
    a = owner.post(
        f"/api/v1/tenants/{tenant_id}/questions/{qid}/answer",
        headers=_csrf(owner),
        json={"answer": "Uploaded to the portal today."},
    )
    assert a.status_code == 200 and a.json()["status"] == "answered"
    again = owner.post(
        f"/api/v1/tenants/{tenant_id}/questions/{qid}/answer",
        headers=_csrf(owner),
        json={"answer": "twice"},
    )
    assert again.status_code == 409
    assert rev.get(f"{base}/queries?status=answered").json()["count"] == 1

    # The escalation still blocks; its author cannot close it, another reviewer can.
    r = _post(rev, f"{base}/journals/{new}/approve")
    assert r.status_code == 409 and r.json()["code"] == "open_queries"
    r = _post(rev, f"{base}/queries/{esc.json()['id']}/resolve", {"response": "Fine by me."})
    assert r.status_code == 403 and r.json()["code"] == "own_escalation"
    owner.cookies.clear()
    _reviewer(owner, tenant_id)  # a second reviewer of the same organisation
    r = _post(
        owner, f"{base}/queries/{esc.json()['id']}/resolve", {"response": "Deed amended; agrees."}
    )
    assert r.status_code == 200 and r.json()["status"] == "resolved"

    # The answered question no longer blocks; the reviewer closes it with a note.
    closed = _post(rev, f"{base}/queries/{qid}/resolve", {"response": "Statement agrees."})
    assert closed.status_code == 200
    assert closed.json()["response"].startswith("Uploaded to the portal today.")
    assert "Reviewer: Statement agrees." in closed.json()["response"]
    r = _post(rev, f"{base}/journals/{new}/approve")
    assert r.status_code == 409 and r.json()["code"] == "period_required"  # past the query gate
