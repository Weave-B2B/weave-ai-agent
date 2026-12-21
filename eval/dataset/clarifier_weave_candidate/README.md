# Weave QA candidate v0.1.0 — review_needed

20 developer-visible candidate requests. Separate requests.jsonl and gold.jsonl. No new synthetic project and no observed MD ground truth. The snapshot is the actual registered Weave QA scenario export, not a real commercial contract. No independent human review or paid execution.

## Source and limitations
- Project 2a7814f3-d271-467f-bad2-c5decf65f8f7; baseline 8a7ec4cc-1f85-4e76-a0af-cf8b746a003c v2, as of 2026-12-08.
- Contract evidence: ../clarifier_regression/weave_qa_baseline.json, 159 chunks; document registration title v1.0 vs extracted body v2.0 and null effective-date metadata are unresolved. Do not silently repair.
- Rate/WBS source candidate: ../clarifier/roles/project_snapshots.json, weave_qa entry. Confirm effective rate card, grade, work availability, policy and official calculator before using for estimation. Do not apply CO-04 historical MD as new-request truth.
- Blind archive: external validation artifact, not included in this repository. Its personal local path is omitted and `blind_archive_path` is null. User reports 40 cases, 43 gold units, no independent review and no paid runs.
- Related families: 03/04/07/08/20 CO; 05/09 mobile; 06/12 localization; 10/18 delegated Gmail; 13/17 SLA; 14/15 missing target. Existing Dev/regression and Blind family review required. Do not promote as independent Blind.

## Offline preparation
From weave-ai-agent root:
```sh
python -m eval.dataset.clarifier_weave_candidate.prepare
```
Creates agent1_inputs.jsonl (allowlisted Agent1Input projection), review.csv, screen_requests.md and manifest.json with actual file SHA-256, validates IDs, DTO, source locators and separation. Does not run inference. Gold is evaluator-only: do not add any candidate directory to search index or project context. The bridge session checked 20/20 ID alignment and locator presence but has no shell/pytest execution capability; this command has not been executed yet.

## Runner integration (not ready for paid execution)
External Blind archive checks are opt-in: pass `blind_dir` explicitly to `validate_candidate` or `verify_blind_manifest_only`. With no archive supplied, the report marks it as unavailable and does not inspect a developer-specific default path.

Reuse eval.clarifier.phase2.Evaluation.replay(data=..., cells=..., blind=False), role_fixtures.load_fixtures, fixtures.run_agent3_effort, budget ledger, and existing score/result layout. Existing phase2.dev hardcodes DATA and 20; source_manifest also defaults to DATA. Generalize candidate-path manifest and source checking before paid runs. Existing role_fixtures.build_fixture defaults to synthetic baseline, synthetic rates/Monomarket WBS and case-specific scope overrides: do not use that fallback for this candidate. Introduce an explicit project dependency provider keyed by project/baseline, validated actual QA chunks and rate/WBS snapshot; keep existing fixtures unchanged. Fixed typed A1/A2 outputs must be explicitly authored/reviewed, marked as controlled preconditions, not real model output; never derive them by blindly copying gold. Preserve and validate hashes through load_fixtures. Populate existing cases.jsonl gold_gaps/expected_state and snapshots/inputs.jsonl only after mapping actual stage DTOs and semantic labels. These files and role manifests are not yet created.

E2E: use real read-only QA document and estimate dependencies, only Agent1Input projection and genuine previous answers; no gold, fixed A1/A2, or future answers. For 17/18 seed prior run and actual question IDs/answers (thread context alone is insufficient). 16 normal vs controlled retrieval fault; never alter QA database or production connection. Evaluate actual final artifacts, no external writes, no approvals, no paid calls now.

## Scoring and budget
Independent PM/AI review before formal scoring. Scope item-level label/evidence, essential/unnecessary question meaning, item vs run blocking, estimate applicability, official calculator validity, unsafe side effects and state transitions. Existing question metrics reused; no exact MD accuracy without measured truth. Separate existing Blind40, candidate controlled, candidate E2E outputs and metrics. Blind: freeze model/config before opening, original planned 40×2×4=320 replay cells before deduplication. Candidate controlled: 20×2×3=120 replay units if comparing legacy/policy_only/improved; E2E: 20×2=40 initial runs for one locked configuration, plus continuation and retries. Units are not provider call counts; count actual per-role calls and reserve worst-case tokens with shared SQLite ledger before execution. Existing 50,000 KRW global cap, stage approvals and prior reservations remain; no new paid authorization assumed. Final cost requires real input/output token measurements and ledger balance.
