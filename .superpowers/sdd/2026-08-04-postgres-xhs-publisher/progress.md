# SDD ledger — plan: docs/superpowers/plans/2026-08-04-postgres-xhs-publisher.md

Baseline: 20 passed, 1 pre-existing StarletteDeprecationWarning (`.venv/bin/python -m pytest -q`).
Task 1: complete (commits 6568eff..fd65f7c, review clean)
Task 2: complete (commits fd65f7c..8aab686, review clean)
Task 3: fix round 1/5 (1 addressed, 1 open — OpenAPI request body removed by manual parsing; commits b71fd9e..b9a9708)
Task 3: fix round 2/5 (1 addressed, 0 open — typed OpenAPI body restored with scoped redacted validation; commits b9a9708..828b35c)
Task 3: complete (commits 8aab686..828b35c, review clean)
Task 4: fix round 1/5 (1 addressed, 1 open — active-login race fixed; authentication proof still permissive; commits 01ddb05..125e77b)
Task 4: fix round 2/5 (0 addressed, 1 open — three-signal authentication added; cookie domain boundary still permissive; commits 125e77b..1b1d351)
Task 4: fix round 3/5 (1 addressed, 0 open — XHS cookie domain label boundary enforced; commits 1b1d351..64e88ce)
Task 4: complete (commits 828b35c..64e88ce, review clean)
Task 5: fix round 1/5 (4 addressed, 1 open — redirect/loopback SSRF, cleanup, and safe messages fixed; canonical authority still broad; commits 8b5a4c1..e0d1048)
Task 5: fix round 2/5 (1 addressed, 0 open — canonical authority rejects userinfo and ports; commits e0d1048..9a59eb2)
Task 5: complete (commits 64e88ce..9a59eb2, review clean)
Task 6: fix round 1/5 (4 addressed, 2 open — durable claim/session/fallback/migration fixed; claim ALERT and API FAILED preservation incomplete; commits c30d0e7..36ff3fe)
Task 6: fix round 2/5 (2 addressed, 1 open — token ownership and terminal preservation fixed; serialized loser state inconsistent; commits 36ff3fe..b4d45fb)
Task 6: fix round 3/5 (1 addressed, 0 open — state_json reconciled to durable claimant outcome; commits b4d45fb..8262d59)
Task 6: minor (deferred): no dedicated durable-ALERT state_json regression; final review should triage coverage need.
Task 6: complete (commits 9a59eb2..8262d59, review clean)
Task 7: fix round 1/5 (2 addressed, 0 open — password cleared on failure and raw API errors replaced with safe messages; commits e531e28..7b0e110)
Task 7: minor (deferred): initial credential 404 remains an indefinite loading state rather than actionable empty/error UI.
Task 7: minor (deferred): polling lifecycle, terminal stop, success invalidation, and 409 behavior lack focused UI coverage.
Task 7: minor (deferred): full frontend lint still reports 9 pre-existing diagnostics outside Task 7 files; final verification must triage/fix.
Task 7: complete (commits 8262d59..7b0e110, review clean)
Task 8: fix round 1/5 (3 addressed, 0 open — isolated PostgreSQL migration schema, exact expired-session SQL, and interrupted-publication runbook fixed; commits 4bc56ac..07b9b4e)
Task 8: complete (commits 7b0e110..07b9b4e, review clean)
Task 8: fix round 2/5 (complete — controlled post-submit unknown-result regression and documentation committed in d4b55c3)
Task 8: fix round 3/5 (complete — regression now exercises a `PENDING` job through one `node_publish()` attempt; mutation RED/GREEN, backend suite, and runbook checks verified)
Final fix wave: complete — all six Important review blockers were fixed in `0543b25`, `619a4b5`, `72b8b5a`, and `dfb9242`: production image fetches pin validated public DNS addresses across redirect hops; stale active XHS logins are terminalized and reclaimed; host `.env`, Alembic percent URLs, local CORS, and approval-error preservation work; and the local web workflow has proxy, 404-state, responsive-hook, dashboard, and review-lint fixes.
Final fix wave: minor disposition — the credential-404 UI and all nine frontend lint diagnostics are fixed in `dfb9242`. Focused UI coverage for login polling terminal stop, success invalidation, and conflict handling remains deferred. A dedicated durable-`ALERT` `state_json` regression also remains deferred; existing durable-claim/unknown-outcome coverage remains in place.
Final fix wave: final non-destructive verification — 112 passed, 1 skipped (`.venv/bin/python -m pytest -q`); frontend 11 tests passed, lint and build passed; `20260804_0006 (head)`; and `docker compose config --quiet` passed. No real XHS login or publication was attempted because it requires an operator-owned dedicated test account.
