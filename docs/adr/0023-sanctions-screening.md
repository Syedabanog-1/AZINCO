# ADR-0023: Sanctions lists and screening

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-20, Phase 1 Step 1.3d; migration 0017) |
| Date | 2026-12-20 |
| Base Standard | §9.6 (sanctions screening before acceptance), §8.7 (decisions by named people, never by an agent), §12 (tenant isolation, audit) |
| Related | ADR-0020 (policy registry), ADR-0021 (KYC parties), ADR-0022 (risk assessment); policy SAN-01 |
| Label | [Source] screening before acceptance, human decisions, audit; [Recommended] the design below |

## Context

Every client, and every person or organisation behind it, is screened against official sanctions
lists before acceptance and again when the parties or the lists change (SAN-01). The lists are
public files that change often. A name match is never proof: a reviewer must decide every
possible match. Telling a client about a possible match could amount to tipping off.

## Decision

1. **Sources.** United Nations Security Council Consolidated List (XML) and UK Sanctions List
   (FCDO, CSV). The Pakistan NACTA list of proscribed persons is published as web pages and PDF
   files, not as a machine-readable file; it is recorded as a gap in the screening pack, and the
   production basis stays false while SAN-01 lists it as a source.
2. **Import is maintenance, not an API call.** `python -m azinco_api.sanctions.importer` runs
   with the owner role, like a migration (`docs/runbooks/sanctions-list-import.md`). The whole file
   is parsed and checked first; a file that is not the expected list changes nothing. The
   import records the operator, file name, SHA-256, size, list date and counts, supersedes the
   previous import of the source and removes its entries (the import record stays), and writes an
   audit event. Importing the active file again changes nothing. XML is parsed with
   `defusedxml`. UK rows are grouped by `Unique ID`; ships are not screened.
3. **Lists are platform data.** Every runtime role may read them; only the owner role may write
   them (row-level security policies and grants).
4. **Deterministic matching.** Names are normalised (compatibility decomposition, accents removed,
   case folded, non-alphanumerics as spaces, titles and legal-form words dropped). Candidates are
   found through shared words (GIN index) and scored with `difflib.SequenceMatcher`: whole-name
   similarity with words sorted, or every word of the shorter name matching a word of the
   longer one. A score at or above `match_threshold` (proposed 0.85) is a possible match. Persons
   are screened against listed individuals, organisations against entities, and the client's own
   name against both. Names in non-Latin script are not matched; a subject with no Latin letters
   or digits is refused and must be recorded in Latin script.
5. **Screening pack.** `rule-packs/kyc/sanctions/<version>/pack.json` holds the sources, the
   threshold, the word ratio, the ignored words and the maximum import age (2 days, proposed).
   Production use needs SAN-01 ACTIVE, naming this pack's id, version and SHA-256, and listing
   exactly its sources.
6. **Runs and results.** A reviewer runs a screening of the client and all current parties
   against the ACTIVE imports; the run stores the imports (file hashes) it used. Each name gets
   `no_match` or a `possible_match` with up to five candidates. The newest run is current; it is
   flagged for rescreening when parties change, a newer list is imported or the pack changes.
7. **Decisions in the database.** `app.sanctions_result_guard()`: only a reviewer of the client
   resolves an open possible match, as `false_positive` or `confirmed_match`, with a reason of at
   least 10 characters; the decider is taken from the session; decisions are final; results of a
   superseded run cannot change; nothing is deleted.
8. **Risk assessment.** An open possible match adds `possible_sanctions_match`, a confirmed match
   adds `confirmed_sanctions_prohibition` (which marks the client as prohibited) to every new
   risk assessment; reviewers cannot leave them out.
9. **No tipping off.** Screening and risk assessments are visible to reviewers only
   (`kyc:verify`, and `review:second_approve` for risk), never to the client.

## Consequences

* Lists must be re-imported regularly; a run made with an import older than the pack's limit
  carries `list_age_warning`. Scheduling the download and import is a later infrastructure step.
* Short, common names produce many possible matches; this is deliberate, because a reviewer
  clears false positives with a reason, while a missed match cannot be detected later.
* Date of birth and nationality are stored with each entry and shown to the reviewer; they are
  not used to score, so the score never hides a match.
