# 09: Held-lease helper

**What to build:** The library gets an `async with` helper that holds a consumer's lease while the caller's code runs.

- **While it is held:** the helper renews the lease in the background, at the cadence decision 0018 chose.
- **On exit:** it releases the lease, whether the body returns, raises or is cancelled.
- **If a renew fails:** the helper does what 0018 decided for that failure, such as cancelling the body with a typed error.

The CLI gets no new command, because it stays one command per route.

The wire facts this relies on (`http-api.md`, "Routes" and the paragraphs on a lease's end and on a lost batch):

- The client sees only `expires_at`, in milliseconds on the server's clock. It knows neither the lease TTL nor the clock offset.
- A pull, ack, nack or renew under the lease extends it. A refused action extends nothing.
- A lease that is not extended lapses some time after `expires_at`. The delay is up to one sweep, plus the sweep in progress and the command being applied, and a sweep reads the clock once. There is no upper bound the client can rely on. After the lapse, every lease route answers `lease_not_active`.
- Release ends the lease and reconciles the held set. A release applied before the lapse succeeds even when it is late.
- A batch lost to a 408 or a disconnect is recovered through the lease read, `GET /consumers/{consumer_id}/lease`, which returns `lease_id` and the held set and does not extend the lease. A pull with `{"limit": 0}` also returns the lease id, and extends the lease.

One fact about the server's clock comes from upstream decision 0026 ("Open point 7: the source"), not `http-api.md`: its clock is anchored monotonic (T55), so after a host suspend that the monotonic clock does not count, its `expires_at` stamps fall behind true time. The hand-back cites it from 0026.

**Constraints:**

- Structured concurrency only (decision 0012, and 0018's ruling on whose task group the helper uses):
  - no detached tasks;
  - the renew loop lives in the task group 0018 chose;
  - every task the helper starts has finished when the `async with` exits, and the helper never cancels a task it did not start, other than the body it wraps, through a cancel scope around that body;
  - cancellation and timeouts use anyio cancel scopes.
- The release on exit runs in a shielded cancel scope, bounded by `anyio.move_on_after` with the bound 0018 chose.
- No mocks (decision 0011). Timing is driven through the injectable interval or clock that 0018 chose, against respx2 only. The renew and release wire contracts are ticket 07's Pact interactions (decisions 0008 and 0009). There are no real sleeps beyond a small bound, and every test runs on asyncio and trio.
- Follow decision 0018 and the spec. Confirm or amend the helper part of `docs/specs/` first on this branch, and say so in the hand-back if it changed.
- Do not weaken `tests/test_structured_concurrency.py`. Today its AST check covers only `anyio.run`, and nothing checks task groups statically. If the helper needs a static rule, such as "no task group outside an `async with`", add it there with a positive control.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 07 (Renew and release). If decision 0018 has the helper offer ack or nack on what it yields, ticket 06 blocks this ticket too. Ticket 01's hand-back flags that, and the maintainer adds the edge here and in the README.

**Status:** implemented by the rebuild ([decision 0021](../../../docs/decisions/0021-rebuild-server-wire-and-end-to-end-tests.md)); the review and rebase boxes are open

## Behaviour

Each criterion is a test on both backends.

- [x] A body that returns normally: the lease was renewed at least once when the body outlasts one interval, and it is released exactly once on exit.
- [x] A body that raises: the release still runs, and the body's exception reaches the caller unchanged. It is not wrapped in an `ExceptionGroup`, unless 0018 decided otherwise.
- [x] The caller cancels the scope around the helper: the release still runs, shielded and within its bound, and the cancellation still propagates.
- [x] A renew answers `lease_not_active` or `lease_not_yours`: the body is cancelled or not, a release is sent or not, and the caller sees the error, each as 0018 decided.
- [x] A renew fails with a transport error or a 408: the helper behaves as 0018 decided, with a test for each path. If 0018 allows retries, a test shows they stop at 0018's bound.
- [x] The release fails or exceeds its bound: the helper exits within the bound, and the caller sees what 0018 says. It never hangs.
- [x] Lost-batch recovery behaves as 0018 decided: done by the helper through the lease read or `limit: 0`, or documented as the caller's job, with an example.
- [x] No task the helper started outlives the `async with`. A test checks this in every path above. If the helper borrows the caller's task group, the test also shows that the caller's other tasks keep running.

## Library surface

- [x] The helper and its error types are public under the names 0018 gives. The CLI does not import them, so they go in `__all__` and not in `tach.toml` `expose`. The exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`, and `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` for any new module, are updated in the same change.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [x] Fail-then-pass evidence in the hand-back:
  - the cancellation test failing when the release is not shielded, then passing;
  - the failed-renew test failing when the renew error is swallowed, then passing.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.

## Hand-back

The helper was built in the rebuild, not as a slice of its own, so there was no separate branch, test plan, or spec amendment: `docs/specs/helper.allium` was implemented as it stood.

### Review table

Neither reviewer of `.scratch/mvp-client/README.md` was run at either moment, so both review boxes stay open for the maintainer, and so does the rebase that belongs to the hand-back review.

`just check` was run in a container whose Python is `3.15.0b4`. Four tooling tests that failed there before the rebuild still fail, so its box stays open too. Ticket 10's hand-back lists them.

### Behaviour and tests

All in `tests/test_hold_lease.py`, on both backends, unless another file is named.

| Criterion | Test |
| --- | --- |
| Normal return | `test_renews_at_every_interval_*`; on a real lease `test_hold_lease_outlives_the_ttl_and_releases` in `tests/test_end_to_end.py` |
| Body raises | `test_body_error_always_wins` |
| Caller cancels | `test_outer_cancellation_wins_over_our_errors`, `test_body_error_wins_over_cancellation_during_release` |
| Renewal refused | `test_ended_lease_is_not_released`; on a real lapse `test_hold_lease_reports_a_lapse` in `tests/test_end_to_end.py` |
| Renewal fails on the way | `test_retryable_failures_*`, `test_failed_renewal_cancels_the_body_and_still_releases` |
| Release fails | `test_failed_release_is_raised_after_a_normal_body`, `test_lost_lease_notes_a_failed_release` |
| Lost batch | The caller's job: the README's recovery example, run by `tests/test_readme.py` |
| No task outlives the block | A check in the shared `Service.hold` of every test, and `test_siblings_never_notice_*` |

### Fail-then-pass evidence

Each change was made to `src/pachinko_client/_hold.py`, run, and undone. After the last one, all of `tests/test_hold_lease.py`, `tests/test_end_to_end.py`, and `tests/test_readme.py` passed again (140 tests).

| Change | Failed |
| --- | --- |
| The release is not shielded | 12 tests, among them every body case of `test_outer_cancellation_wins_over_our_errors` |
| The renewal's error is swallowed | All 14 cases of `test_failed_renewal_cancels_the_body_and_still_releases` and `test_ended_lease_is_not_released`, and both of `test_hold_lease_reports_a_lapse` |
| The lease is never renewed | Both cases of `test_hold_lease_outlives_the_ttl_and_releases` and of `test_hold_lease_reports_a_lapse` |

### Wire facts relied on

Renew and release as decision 0021 states them, checked against the service itself rather than read from `http-api.md`: a renewal extends `expires_at`, a lapsed lease answers `lease_not_active`, and a release answers the pocket's fate and the lease id.

### Spec divergence

None. On trio, a cancelled scope rebuilds an `ExceptionGroup` that the body raised, so the helper carries the body's exception past the scope to keep it unchanged, as the specification asks.
