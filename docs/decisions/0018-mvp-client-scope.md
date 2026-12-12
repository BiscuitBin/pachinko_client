# 0018: MVP client scope and wire contract

## Status

Accepted

## Context

`pachinko-client` currently ships only a package skeleton (`__version__` and version/help CLI commands). Tickets 02–10 in [`.scratch/mvp-client/README.md`](../../.scratch/mvp-client/README.md) build the MVP pure-Python `anyio` library and Typer CLI against the `pachinko` HTTP/JSON work-queue service (`BiscuitBin/pachinko`, branch `quint-spec`).

Three points are already fixed by the maintainer and are restated here without reopening them:

- **Routes:** the library and CLI cover all ten routes exposed by `pachinko serve` — single publish, batch publish, pull, lease read, ack, nack, renew, release, `healthz`, and `readyz`.
- **Held-lease helper:** the library adds a structured-concurrency `async with` helper that renews and releases a held lease; the CLI stays one command per route.
- **Verification:** wire verification uses Pact consumer contracts and `respx2` only, with no live service ([decision 0008](0008-pact-contract-testing.md), [decision 0009](0009-respx2-for-client-http-faking.md)).

This record settles every remaining design question so tickets 02–10 build against one definite specification without guessing. It also records the authoritative upstream pin (re-pinned by maintainer ruling on 2026-12-11) and aligns client vocabulary with [docs/terminology.md](../terminology.md).

## Decision

### 1. Upstream pin and wire changes

The authoritative upstream wire contract is **`BiscuitBin/pachinko`**, branch **`quint-spec`**, commit **`2df967e4149c31a71b515d55093835d84905494e`** (`2df967e`), fetched **2026-12-11**. Upstream [`docs/reference/http-api.md`](https://github.com/BiscuitBin/pachinko/blob/2df967e4149c31a71b515d55093835d84905494e/docs/reference/http-api.md) owns the wire.

This re-pins upstream from `6778e9bb353af899382b127a4c20b6610dac58eb` (`6778e9b`), which [`.scratch/mvp-client/README.md`](../../.scratch/mvp-client/README.md) and tickets 03–10 quote. Under that README's precedence rule, the change table below wins over every contradictory passage or checkbox in tickets 02–10.

#### Wire diff in `http-api.md` (`6778e9b` to `2df967e`)

Only upstream PR #93 (T51) merged between `6778e9b` and `2df967e`. Every change in `docs/reference/http-api.md` across that range is listed below:

| Fact before (`6778e9b`) | Fact after (`2df967e`) | `http-api.md` section |
| --- | --- | --- |
| `POST /leases/{lease_id}/ack` answers `200 {"outcome": "acked"}` | Answers `200 {"expires_at": <ms>}` (`at + --lease-ttl-ms`, where `at = max(clock, queue.latest)`) | Routes (table and mark paragraph) |
| `POST /leases/{lease_id}/nack` answers `200 {"outcome": "nacked"}` | Answers `200 {"expires_at": <ms>}` (`at + --lease-ttl-ms`) | Routes (table and mark paragraph) |
| A repeat ack or nack "answers as the first did and changes nothing but `expires_at`"; ack, nack, and renew "move `expires_at` to now plus `--lease-ttl-ms`; a refused action moves and resets nothing" | A repeat sets `expires_at` to `at + --lease-ttl-ms` just as a first mark does and answers that `expires_at`, changing nothing else; a repeat may answer the same `expires_at` (within the same millisecond or when the clock sits behind `queue.latest`), and nothing in the answer tells a repeat from a first mark. Ack, nack, and renew each set `expires_at` to `at + --lease-ttl-ms`; a refused action changes and resets nothing | Routes (mark paragraph) |
| `POST /leases/{lease_id}/release` answers `200 {"pocket": "queued"}` or `{"pocket": "idle"}`; `lease_id` is carried on batches and `GET /consumers/{consumer_id}/lease` only | Answers `200 {"pocket": "queued", "lease_id": "<uuidv7>"}` or `{"pocket": "idle", "lease_id": "<uuidv7>"}`; `lease_id` is carried on batches, `GET /consumers/{consumer_id}/lease`, and `POST /leases/{lease_id}/release` | Routes (table, `lease_id` paragraph, and lease-end paragraph) |

#### Status of README's "Ruled, not landed" items at `2df967e`

| Upstream item | Status at `2df967e` | Wire impact for MVP |
| --- | --- | --- |
| T51 (decision 0025, "The wire" rows 1, 2, 9) | **Landed** (`2df967e`, PR #93) | Absorbed by this pin. T51's remaining rulings concern only upstream's library, model, and double; nothing new was ruled about the wire between `6778e9b` and `2df967e`. |
| T46 (decision 0025, "The wire" row 4: `nothing_claimed`) | Not landed | Pull with `limit <= 0` and no lease still claims a queued pocket (empty batch) or answers `no_pocket`. |
| T48 (signed 64-bit rank bound) | Not landed | No wire change (`400 bad_request` already applies). |
| T52 (named refusals in spec/library/double) | Not landed | No wire change (error body and 11-row status map unchanged). |
| T60 (`PUT /records/{*name}`, key rules, `InvalidRecordName`, `pocket_key` on ack/nack) | Not landed | Unchanged between `6778e9b` and `2df967e` (`docs/decisions/0025-caller-contract.md` and `tickets/T60-record-names-and-put-route.md` are identical; `docs/decisions/0030-record-names-and-put-route.md` does not exist). Single publish stays `PUT /pockets/{pocket_key}/records/{record_key}`; ack/nack bodies omit `pocket_key`. |

#### Ticket checkboxes overridden by the re-pin

- **Ticket 06 (`06-ack-and-nack.md`):** Library bullets 1 and 4 (`ack` and `nack` decode `{"expires_at": <int>}`, not `{"outcome": "acked" | "nacked"}`; pre-T51 `{"outcome": "acked"}` / `{"outcome": "nacked"}` is now the malformed answer that raises `ProtocolError`); Contract bullets 1–3 (Pact interactions for `ack`, `nack`, and repeat `ack` expect `200 {"expires_at": <int>}`).
- **Ticket 07 (`07-renew-and-release.md`):** Library bullet 2 (`lease_id` on release is now required and returned on `ReleaseResult`, not an extra field; a release reply missing `lease_id` fails closed with `ProtocolError`); Contract bullets 2–3 (Pact interactions for `queued` and `idle` release replies include `"lease_id"`).
- **Ticket 09 (`09-held-lease-helper.md`):** No checkbox text conflicts, but `respx2` stubs for `release` must return `{"pocket": ..., "lease_id": ...}` to match `ReleaseResult`.
- **Ticket 05 (`05-pull-and-read-the-lease.md`):** No checkbox overridden by the `6778e9b` to `2df967e` wire diff (only T46 remains unlanded for pull).
- **Ticket 10 (`10-mvp-close-out.md`):** Follow-ups bullet 2 lists `(T51, T46, T60)`; T51 is already absorbed at `2df967e`, leaving only T46 and T60 as unlanded wire drift.

### 2. Terminology alignment

[docs/terminology.md](../terminology.md) is refreshed to upstream `docs/project/terminology.md` at `2df967e`. Upstream reserves bare **Outcome** for a specification trigger-chain unit and defines **Publish outcome** (`PublishOutcome`) and **Pocket fate** (`PocketFate`) directly. To avoid clashing with upstream's **Outcome**, `pachinko-client`:

- adopts `PublishOutcome` (`created`, `new_key`, `superseded`, `stale`) and `PocketFate` (`queued`, `idle`);
- introduces **`BatchPublishOutcome`** (`created`, `new_key`, `superseded`, `stale`, `equal_rank`) for per-row `POST /records` answers, because upstream's `PublishOutcome` excludes `equal_rank`;
- introduces **`PullResult`** (`Batch | NoPocket`) for `POST /consumers/{consumer_id}/pull` instead of bare `Outcome` or `Batch | None`, leaving room to add `NothingClaimed` additively when T46 lands.

All public symbols, CLI commands, and docs obey the "Words to avoid" table in [docs/terminology.md](../terminology.md).

### 3. Error model

Service refusals reach library callers as **typed exceptions** rooted at `PachinkoError` (single inheritance, Python 3.11+ per [decision 0003](0003-python-floor.md)), never as untyped dicts or raw `httpx2` exceptions. Typed exceptions let callers handle specific refusals, handle all refusals uniformly via `RefusalError`, and let `hold_lease` distinguish lease refusals from timeouts and transport failures without inspecting strings.

```text
PachinkoError (Exception)
├── ClientClosedError                    # unentered/closed PachinkoClient, or closed supplied httpx2.AsyncClient
├── InvalidArgumentError
├── TransportError                       # detail: str; __cause__ is httpx2.RequestError (or None on attempt timeout)
│   └── TransportTimeoutError            # httpx2.TimeoutException, or renew_attempt_timeout expiry in hold_lease
├── ProtocolError                        # status_code: int, detail: str, body_excerpt: str | None
├── RefusalError                         # status_code: int, code: str, message: str
│   ├── BadRequestError                  # 400 bad_request
│   ├── EqualRankError                   # 409 equal_rank
│   ├── LeaseNotActiveError              # 409 lease_not_active
│   ├── LeaseNotYoursError               # 403 lease_not_yours
│   ├── RecordNotHeldError               # 404 record_not_held
│   ├── MarkConflictError                # 409 mark_conflict
│   ├── TooManyRowsError                 # 413 too_many_rows
│   ├── PayloadTooLargeError             # 413 payload_too_large
│   ├── BodyTooLargeError                # 413 body_too_large
│   ├── NotReadyError                    # 503 not_ready (every route except readyz)
│   └── RequestTimeoutError              # 408 request_timeout
│       └── PullTimeoutError             # 408 request_timeout on pull; adds consumer_id: str
├── LeaseLostError                       # hold_lease only: lease_id, consumer_id, cause: Exception
└── LeaseReleaseError                    # hold_lease only: lease_id, consumer_id, cause: Exception | None, *, timed_out: bool
```

Data-vs-refusal split and pull recovery signal:

- **`equal_rank`:** On single publish (`PUT /pockets/{pocket_key}/records/{record_key}`), `409 equal_rank` raises `EqualRankError` because the service rejected the request and applied nothing. On batch publish (`POST /records`), per-row `"equal_rank"` is returned inside `BatchPublishResult.outcomes` as `BatchPublishOutcome.EQUAL_RANK` because the service answered `200` and applied other rows independently.
- **`no_pocket` on pull:** `200 {"outcome": "no_pocket"}` returns `NoPocket()` (member of `PullResult = Batch | NoPocket`); finding no pocket is data, not a refusal (`http-api.md`, "Routes").
- **No lease on lease read:** `204` with empty body returns `None` (return type `Lease | None`); holding no lease is data (`http-api.md`, "Routes").
- **Not ready on `readyz`:** `503 {"error": "not_ready", "message": "<text>"}` on `GET /readyz` returns `ReadinessStatus(ready=False, message=<text>)` because reporting `starting` or `stopping` is the probe's primary data output. On every other route, `503 not_ready` raises `NotReadyError`.
- **Lost-batch ambiguity on `pull` (`408`, transport failures, and protocol errors):** A service `408 request_timeout` on `pull` raises `PullTimeoutError` (exit `31` in the CLI). A client read timeout, dropped connection, or other transport failure on `pull` raises the shared `TransportTimeoutError` (exit `11`) or `TransportError` (exit `10`), and an unexpected status (such as a proxy `502`/`504` after the service applied the pull) or a malformed `200` batch body raises `ProtocolError` (exit `12`), keeping transport and protocol exit codes uniform across every CLI command (including offline loopback smoke tests). Because any of these failures after the request reached the service can hide an already-granted lease and held batch in the exact same way as `408` (`http-api.md`, "Routes", lost-batch paragraph), callers **must follow the recover-first rule for `PullTimeoutError`, any `TransportError`/`TransportTimeoutError`, and `ProtocolError` on `pull`**: call `get_lease(consumer_id)` before pulling again (which is read-only and returns `None` harmlessly if the pull never reached the service).

### 4. Wire edges and shared codecs

#### Fail-closed protocol handling

The refusal decoder checks `(status_code, code)` strictly against the 11-row map in `http-api.md` ("Errors"):

| Wire `error` code | Required HTTP status | Mapped exception |
| --- | --- | --- |
| `bad_request` | `400` | `BadRequestError` |
| `lease_not_yours` | `403` | `LeaseNotYoursError` |
| `record_not_held` | `404` | `RecordNotHeldError` |
| `request_timeout` | `408` | `RequestTimeoutError` (`PullTimeoutError` on `pull`) |
| `equal_rank` | `409` | `EqualRankError` |
| `lease_not_active` | `409` | `LeaseNotActiveError` |
| `mark_conflict` | `409` | `MarkConflictError` |
| `too_many_rows` | `413` | `TooManyRowsError` |
| `payload_too_large` | `413` | `PayloadTooLargeError` |
| `body_too_large` | `413` | `BodyTooLargeError` |
| `not_ready` | `503` | `NotReadyError` (data result on `readyz`) |

The client **fails closed with `ProtocolError`** (with `status_code`, diagnostic `detail`, and `body_excerpt` truncated to 256 UTF-8 characters) on all of the following:

- an unknown refusal `error` code (including any future refusal code not in the table above);
- a known refusal `error` code returned at any HTTP status other than its row above;
- a non-2xx refusal whose body is not a JSON object with string `error` and string `message`;
- an unexpected HTTP status (including `3xx` — `follow_redirects=False` is passed on every request for both owned and caller-supplied `httpx2.AsyncClient` instances — empty `404`, `414 URI Too Long`, `500`, or `201`);
- `httpx2.HTTPStatusError` raised by an event hook registered on a caller-supplied `httpx2.AsyncClient`;
- a 2xx body that is not valid JSON of the expected shape, misses a required field, carries the wrong JSON type (explicitly rejecting `bool` where `int` is required), or carries an unknown enum value (`outcome`, per-row batch outcome, `mark`, or `pocket`);
- a `204` response with a non-empty body (`readyz` or `get_lease`), a `200` `healthz` whose text is not exact `"ok"`, or a `200` `get_lease` with an empty body.

#### `408 request_timeout`, `503 not_ready`, transport failures, and retry safety

The MVP **never retries automatically** on any route method (`408`, `503`, or transport failure). The sole exception is the bounded renew retry inside `hold_lease` (Section 8). Per upstream [`http-api.md`, "Request timeout"](https://github.com/BiscuitBin/pachinko/blob/2df967e4149c31a71b515d55093835d84905494e/docs/reference/http-api.md#request-timeout) and [`http-api.md`, "Shutdown"](https://github.com/BiscuitBin/pachinko/blob/2df967e4149c31a71b515d55093835d84905494e/docs/reference/http-api.md#shutdown), a command handed to the service's owner before a `408` or a disconnect is not withdrawn, and during shutdown routes answer `503 not_ready` once the owner stops (the queue is in memory, so a restarted service starts empty).

| Route | Safe to retry after `408` or `TransportError`? | Effect of retrying after `408` or a transport failure (and `ProtocolError` on `pull`) |
| --- | --- | --- |
| `PUT /pockets/{pocket_key}/records/{record_key}` | Yes (upstream `408` guarantee; inferred for transport failures) | Upstream `http-api.md` ("Request timeout") guarantees retry safety after a publish `408`; retry safety after a `TransportError`/`TransportTimeoutError` is this record's inference from that same paragraph and "Shutdown" (which tells a client seeing a closed connection to retry). A retry returning `stale` or `409 equal_rank` shows that rank or higher is stored, not proof that the first attempt landed. |
| `POST /records` | Yes (upstream `408` guarantee; inferred for transport failures) | Upstream `http-api.md` ("Request timeout") guarantees retry safety after a publish `408`; retry safety after a `TransportError`/`TransportTimeoutError` is this record's inference from that same paragraph and "Shutdown" (which tells a client seeing a closed connection to retry). Rows apply independently in order; per-row `stale` or `equal_rank` does not prove the first attempt landed. |
| `POST /consumers/{consumer_id}/pull` | **No — recover first** | `PullTimeoutError` (`408`), any `TransportError`/`TransportTimeoutError` (disconnect or read timeout after the request reached the service), and `ProtocolError` (such as a proxy `502`/`504` after the service applied the pull, or a malformed `200` batch body) may all hide a claimed pocket and held records that are never handed out again under that lease. A retry pulls *more* records under the same lease (or claims a pocket if none was claimed). Callers must recover first via `get_lease(consumer_id)` before pulling again. |
| `GET /consumers/{consumer_id}/lease` | Yes (read-only) | Idempotent read after `408` or any `TransportError`/`TransportTimeoutError`; does not extend the lease or mutate state. |
| `POST /leases/{lease_id}/ack` | Yes (same mark only) | Fenced to `lease_id`. After `408` or a transport failure, if the first ack landed, a repeat sets `expires_at` and answers `expires_at` (indistinguishable from a first mark). If the lease ended meanwhile, the retry answers `409 lease_not_active`, which does not tell whether the first mark applied before the lease ended. Switching to `nack` yields `409 mark_conflict`. |
| `POST /leases/{lease_id}/nack` | Yes (same mark only) | Same as `ack` for `nack` (including `409 lease_not_active` not telling whether the first mark applied before the lease ended). |
| `POST /leases/{lease_id}/renew` | Yes (fenced) | After `408` or a transport failure, harmlessly extends the same lease again, or answers `409 lease_not_active` if it ended. |
| `POST /leases/{lease_id}/release` | **No (loses pocket fate)** | After `408` or a post-send transport failure, if the first release already applied, a retry answers `409 lease_not_active`, and the pocket's `PocketFate` (`queued` or `idle`) is lost (the caller already knows `lease_id`). |
| `GET /healthz` | Yes (read-only; unbounded by request timeout) | Idempotent liveness check after `408` or any transport failure. |
| `GET /readyz` | Yes (read-only; unbounded by request timeout) | Idempotent readiness check after `408` or any transport failure. |

#### Transport and hook error mapping (`httpx2 2.18.1`)

No raw `httpx2` exception (nor `httpx2`'s closed-client `RuntimeError`) escapes a public `PachinkoClient` method:

- `httpx2.TimeoutException` (`ConnectTimeout`, `ReadTimeout`, `WriteTimeout`, `PoolTimeout`) maps to `TransportTimeoutError` (chained `from exc`).
- Every other `httpx2.RequestError` (`ConnectError`, `ReadError`, `WriteError`, `CloseError`, `ProxyError`, `UnsupportedProtocol`, `httpx2.ProtocolError`, `SSEError`, `DecodingError`, `TooManyRedirects`) maps to `TransportError` (chained `from exc`).
- `httpx2.InvalidURL` (which inherits directly from `Exception`, not `httpx2.HTTPError`) maps to `InvalidArgumentError` (chained `from exc`).
- `httpx2.HTTPStatusError` (which inherits from `httpx2.HTTPError`, not `RequestError`): `PachinkoClient` itself never calls `response.raise_for_status()`, but a caller-supplied `httpx2.AsyncClient` can register a response hook that does. Catch `httpx2.HTTPStatusError` and map it to `ProtocolError` (`status_code=exc.response.status_code`, diagnostic `detail`, `body_excerpt`, chained `from exc`).
- A closed caller-supplied `httpx2.AsyncClient` (which raises bare `RuntimeError("Cannot send a request, as the client has been closed.")` in `httpx2 2.18.1`) maps to `ClientClosedError` (checked via `is_closed` at entry and before sending, and caught when `RuntimeError` occurs while `is_closed` is `True`).
- Any other arbitrary non-`httpx2` `Exception` raised by a caller-supplied custom transport or hook propagates unchanged from direct route calls, is caught as a fatal `LeaseLostError(cause=exc)` inside `hold_lease`'s `_renew_loop` so it never escapes into `task_group`, and is caught as `LeaseReleaseError(cause=exc, timed_out=False)` during `hold_lease`'s exit release so it follows the precedence table and never replaces `body_exc` or escapes raw (Section 8).

#### Identifiers, path-segment encoding, T60 rules, and URL length

- **Empty values and lone surrogates:**
  - Every string identifier (`pocket_key`, `record_key`, `consumer_id`, `lease_id`) must be a `str` encodable as strict UTF-8 (rejecting non-`str` and lone UTF-16 surrogates `\ud800`–`\udfff`, which otherwise raise `UnicodeEncodeError` from `urllib.parse.quote`) with `InvalidArgumentError`.
  - **Empty string `""` is refused** with `InvalidArgumentError` before sending on:
    - `pocket_key` and `record_key` in `publish` and `publish_batch` / `PublishRecord` (avoids the pinned single-`PUT` router 404 on empty `record_key`, avoids empty path segments, keeps single and batch publish consistent, and aligns with T60's ruled ban on empty publish keys);
    - `consumer_id` on every consumer and lease route (`pull`, `get_lease`, `ack`, `nack`, `renew`, `release`, `hold_lease`);
    - `lease_id` (implied by the 36-character UUID shape check).
  - **Empty string `""` is accepted** on:
    - **Response decoding** of `Batch` and `Lease` (`pocket_key` and `record_key` need only be `str`), because another publisher against the pinned service can publish empty keys via `POST /records` (or an empty `pocket_key` via `PUT`), and failing closed on decode would discard an already-granted lease and held batch;
    - **`record_key` in `ack` and `nack`** (where `record_key` travels in the JSON body, not in the URL path), so a consumer that receives a held record with `record_key == ""` from another publisher can still settle it.
- **Unlanded T60 key rules:** Before T60 lands, the client does **not** enforce T60's remaining key rules (forbidding `/` in `record_key`, 1,024-byte full-name limit, forbidding NUL/CR/LF, or forbidding `.`/`..` segments). At `2df967e`, the pinned service accepts those keys (its own HTTP test sends `/` in `pocket_key` as `%2F` per T60 "What exists today"), and enforcing unlanded rules early would reject keys the service accepts while T60's wire details remain open.
- **Path-segment encoding:** One shared encoder `encode_path_segment(value: str) -> str` encodes every path parameter (`pocket_key`, `record_key`, `consumer_id`, `lease_id`):
  1. Validate non-empty and strict UTF-8 (`InvalidArgumentError` otherwise).
  2. Map exact `"."` to `"%2E"` and exact `".."` to `"%2E%2E"`. Measured on `httpx2 2.18.1`: plain `.` and `..` remain unencoded after `urllib.parse.quote(safe="")` and are stripped by URL normalization, whereas `%2E` and `%2E%2E` survive unchanged on the wire.
  3. Encode all other values once with `urllib.parse.quote(value, safe="", encoding="utf-8", errors="strict")`. Measured on `httpx2 2.18.1`: `%2F`, `%25`, `%20`, `%3F`, `%23`, `%2B`, and UTF-8 percent escapes survive unchanged on the wire, and base-URL path prefixes are preserved.
- **JSON body identifiers:** `pocket_key`, `record_key`, and `consumer_id` in JSON bodies (`POST /records`, `ack`, `nack`, `renew`, `release`) are validated as above and sent **unencoded** (e.g. `"a/b"` stays `"a/b"`).
- **URL length (owned vs. caller-supplied `httpx2.AsyncClient`):** Measured on `httpx2 2.18.1`, `httpx2` enforces its 65,536-character limit per URL string or component it parses (raising `httpx2.InvalidURL`, mapped to `InvalidArgumentError`), while the service router caps encoded HTTP/1.1 request targets at 65,534 bytes (`414 URI Too Long`, T60 "Context"):
  - With an **owned** `httpx2.AsyncClient(base_url=self._base_url, ...)`, the client passes a relative `route_path`, so `httpx2`'s 65,536-character limit applies to `route_path` alone; an encoded request target of 65,535–65,536 bytes (or longer with a base-URL path prefix) can reach the service and receive `414 URI Too Long`.
  - With a **caller-supplied** `http_client`, the client passes the absolute URL `f"{self._base_url}{route_path}"`, so `httpx2`'s 65,536-character limit applies to the full absolute URL string (raising `httpx2.InvalidURL` -> `InvalidArgumentError` before sending, earlier by the scheme/authority/prefix length).
  - The client does not hard-code a 65,534-byte cap (that cap is an undocumented router detail, not an `http-api.md` contract); any HTTP `414` received fails closed with `ProtocolError(status_code=414)`.

#### Exact request bodies, ranks, payloads, `LeaseId`, and pull `limit`

- **Exact request bodies (T54):** Because the pinned service refuses any unknown JSON request field with `400 bad_request`, every route sends strictly the fields `http-api.md` documents and nothing else (no `publisher_id`, no `pocket_key` on `ack`/`nack`).
- **Rank range:** Signed 64-bit integer `[-9223372036854775808, 9223372036854775807]` (`-2**63` to `2**63 - 1`, inclusive). Reject `bool`, non-`int`, and out-of-range values before sending with `InvalidArgumentError` (on `publish` and on `PublishRecord` construction / `publish_batch`), and reject invalid or out-of-range decoded ranks in responses with `ProtocolError`.
- **Payloads and version-independent canonical base64:** Library methods accept `bytes` strictly (rejecting non-`bytes` with `InvalidArgumentError`) and encode via **`encode_payload(payload: bytes) -> str`** (`base64.b64encode(payload).decode("ascii")`, standard RFC 4648 alphabet with `=` padding). Measured across Python versions, `base64.b64decode("YWJj=", validate=True)` succeeds on Python 3.11.15 but raises on Python 3.14.8 and 3.15.0; therefore **`decode_payload(encoded: str) -> bytes`** enforces a version-independent canonical check raising `InvalidArgumentError` unless:
  1. `isinstance(encoded, str)` and `encoded.isascii()`;
  2. `len(encoded) % 4 == 0`;
  3. `decoded = base64.b64decode(encoded.encode("ascii"), validate=True)` succeeds; and
  4. `base64.b64encode(decoded).decode("ascii") == encoded` (re-encode and compare, rejecting non-canonical padding bits, excess `=`, whitespace, and URL-safe alphabets identically on Python 3.11–3.15).
- **Empty payloads and decode error mapping:** Empty `b""` round-trips as `""`. Wire response decoders (`pull`, `get_lease`) call `decode_payload` and wrap `InvalidArgumentError` into `ProtocolError`; CLI `publish-batch` calls `decode_payload` directly so bad input maps cleanly to `invalid_argument` (exit `2`).
- **Lease id (`LeaseId`):** Public frozen value object `LeaseId(value: str)` (with `__str__` returning `value`) enforcing the service parser's exact 36-character hyphenated lower-case UUID shape via **`re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value)`**. **`re.match` with `^...$` is forbidden** because `$` matches before a trailing newline (`"<uuid>\n"`). **Version and variant bits are intentionally NOT checked.**
  - Malformed strings (empty, upper-case, mixed-case, unhyphenated, non-hex, trailing newline) fail fast with `InvalidArgumentError` before sending (preventing guaranteed `400 bad_request` calls).
  - A 36-character hyphenated lower-case non-v7 UUID (such as UUIDv4) passes client shape validation and reaches the service, preserving its `409 lease_not_active` refusal rather than turning a 409 into a client-side error.
  - Lease route methods and `hold_lease` accept `LeaseId | str` and coerce via `LeaseId`, then pass `lease_id.value` through `encode_path_segment`.
  - Invalid `lease_id` shapes in service responses (`Batch`, `Lease`, `ReleaseResult`) raise `ProtocolError`.
- **Pull `limit`:** Refuse `bool`, non-`int`, and `limit < 0` on the client with `InvalidArgumentError`. Always allow `limit == 0` (used to extend an active lease without pulling records and as a secondary lost-batch recovery option). Do not cap `limit` at the service's default `--max-pull-batch` (100), because operators can change it and the service clamps higher values (`http-api.md`, "Routes").

#### Shared wire codecs owned by ticket 03

Ticket 03 builds and unit-tests these six shared codecs so parallel tickets 04–08 and the CLI never duplicate them:

1. `encode_path_segment(value: str) -> str` (internal codec)
2. `validate_identifier(value: str, *, field: str, allow_empty: bool = False) -> str` (internal codec; `allow_empty=True` used only for `ack`/`nack`'s JSON `record_key`)
3. `encode_payload(payload: bytes) -> str` and `decode_payload(encoded: str) -> bytes` (public functions in `__all__` from ticket 03; exposed to `cli.py` via `tach.toml` `expose` in ticket 05 for `encode_payload` and ticket 08 for `decode_payload`)
4. `validate_rank(rank: int) -> int` (internal codec, plus response-side wrapper raising `ProtocolError`)
5. `LeaseId` (public in `__all__`) and `coerce_lease_id(lease_id: LeaseId | str) -> LeaseId` (internal helper)
6. Shared refusal decoder & strict JSON field helpers (rejecting `bool` for `int` fields, requiring non-negative `int` for `expires_at`, and verifying `(status_code, code)` pairs).

### 5. Response validation and result types

All result and input dataclasses are `@dataclass(frozen=True, slots=True)`; all string enums inherit `enum.StrEnum`.

| Route | Success wire shape at `2df967e` | Return type and fields |
| --- | --- | --- |
| `GET /healthz` | `200` exact text `"ok"` | `HealthStatus(ok: Literal[True] = True)` |
| `GET /readyz` | `204` empty body, or `503 {"error": "not_ready", "message": "<text>"}` | `ReadinessStatus(ready: bool, message: str \| None = None)` |
| `PUT /pockets/{pocket_key}/records/{record_key}` | `200 {"outcome": "created" \| "new_key" \| "superseded" \| "stale"}` | `PublishOutcome` (`StrEnum`: `CREATED`, `NEW_KEY`, `SUPERSEDED`, `STALE`) |
| `POST /records` | `200 {"outcomes": ["created" \| "new_key" \| "superseded" \| "stale" \| "equal_rank", ...]}` | `BatchPublishResult(outcomes: tuple[BatchPublishOutcome, ...])` |
| `POST /consumers/{consumer_id}/pull` | `200 {"outcome": "batch", "lease_id", "pocket_key", "expires_at", "records": [...]}` or `200 {"outcome": "no_pocket"}` | `PullResult` (`TypeAlias = Batch \| NoPocket`), where `Batch(lease_id: LeaseId, pocket_key: str, expires_at: int, records: tuple[PulledRecord, ...])`, `PulledRecord(record_key: str, rank: int, payload: bytes)`, `NoPocket()` |
| `GET /consumers/{consumer_id}/lease` | `200 {"lease_id", "pocket_key", "expires_at", "records": [{"record_key", "rank", "payload", "mark"}]}` or `204` empty body | `Lease \| None`, where `Lease(lease_id: LeaseId, pocket_key: str, expires_at: int, records: tuple[HeldRecord, ...])`, `HeldRecord(record_key: str, rank: int, payload: bytes, mark: Mark)`, `Mark` (`StrEnum`: `UNSETTLED`, `ACKED`, `NACKED`) |
| `POST /leases/{lease_id}/ack` | `200 {"expires_at": <int>}` | `MarkResult(expires_at: int)` |
| `POST /leases/{lease_id}/nack` | `200 {"expires_at": <int>}` | `MarkResult(expires_at: int)` |
| `POST /leases/{lease_id}/renew` | `200 {"expires_at": <int>}` | `RenewResult(expires_at: int)` |
| `POST /leases/{lease_id}/release` | `200 {"pocket": "queued" \| "idle", "lease_id": "<uuidv7>"}` | `ReleaseResult(pocket: PocketFate, lease_id: LeaseId)`, `PocketFate` (`StrEnum`: `QUEUED`, `IDLE`) |

Input row type for `publish_batch`:

```python
@dataclass(frozen=True, slots=True)
class PublishRecord:
    pocket_key: str
    record_key: str
    rank: int
    payload: bytes
```

`PublishRecord` validates on construction in `__post_init__` using ticket 03's shared codecs (`validate_identifier` with `allow_empty=False` on `pocket_key` and `record_key`, `validate_rank` on `rank`, and `isinstance(payload, bytes)` check), raising `InvalidArgumentError`. `publish_batch` additionally rejects an empty `records` sequence or any non-`PublishRecord` element with `InvalidArgumentError` before sending anything.

Response-validation rules:

- **Why `HealthStatus(ok: Literal[True] = True)` exists:** Any `healthz` reply other than `200` with exact text `"ok"` raises `ProtocolError` (or `RefusalError`), so a returned `HealthStatus` can only ever be healthy. Typing `ok` as `Literal[True]` communicates that statically (preventing dead `if not status.ok:` branches) while returning a named result object symmetric with `ReadinessStatus` and extensible additively if `/healthz` ever grows metadata.
- **Extra unknown JSON fields:** Ignored on 200 JSON objects and valid refusal JSON objects for additive forward compatibility. Missing required fields always raise `ProtocolError`.
- **Empty keys on decode:** `Batch.pocket_key`, `Lease.pocket_key`, `PulledRecord.record_key`, and `HeldRecord.record_key` accept any `str` including `""` (see Section 4).
- **Post-T51 required shapes:** `ack` and `nack` require non-negative `int` (not `bool`) `expires_at` (pre-T51 `{"outcome": "acked"}` or `{"outcome": "nacked"}` fails closed with `ProtocolError`). `release` requires both `pocket` (`queued` or `idle`) and `lease_id`, and `lease_id` must match the requested `lease_id` (pre-T51 `{"pocket": "queued"}` without `lease_id`, invalid shape, or a mismatched `lease_id` fails closed with `ProtocolError`). `get_lease` 200 requires `lease_id` (missing `lease_id` or empty body fails closed with `ProtocolError`).
- **Batch publish validation:** An empty input `records` sequence raises `InvalidArgumentError` before sending. A 200 response where `len(outcomes) != len(records)` raises `ProtocolError`.
- **Refusal `message` text:** Never parsed by the client; passed through verbatim on `RefusalError.message` (and `ReadinessStatus.message`). Batch refusals format row positions two ways at the pin (`records[n]` 0-based for JSON deserialization vs `row N` 1-based for base64/size checks), so parsing prose messages would be brittle.
- **`expires_at` clock semantics:** On `Batch`, `Lease`, `MarkResult`, `RenewResult`, and `HeldLease`, `expires_at` is a non-negative `int` count of milliseconds since the Unix epoch on the service's anchored monotonic clock (upstream decision 0026, "Open point 7: the source"). Docstrings state explicitly that `expires_at` is not comparable with the local wall clock and falls behind wall time across a host suspend.
- **Separate `MarkResult` and `RenewResult`:** Kept as distinct types even though both hold `expires_at: int`, so parallel tickets 06 and 07 each own their own exported type without conflict and the two routes remain decoupled if either evolves independently.

### 6. Client lifecycle

`PachinkoClient` is a single-use async context manager (`NEW -> OPEN -> CLOSED`):

```python
class PachinkoClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: ClientTimeout | float = DEFAULT_TIMEOUT,
        trust_env: bool | None = None,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None: ...
```

- **Base URL validation and normalization:** Measured on `httpx2 2.18.1`, `httpx2` accepts empty strings, `ftp://`, schemeless `h:1`, hostless `http://`, query strings, and userinfo (`http://u:p@h:1`). `PachinkoClient.__init__` validates `base_url` strictly and raises `InvalidArgumentError` unless:
  1. `base_url` is a non-empty strict-UTF-8 `str` with no leading/trailing whitespace or ASCII control characters and parses with `httpx2.URL`;
  2. scheme is `http` or `https` (normalized to lower-case);
  3. host is non-empty (and port, if given, is `1..65535`);
  4. userinfo (username/password), query string, and fragment are all absent.
- **Base URL path prefix:** Any path prefix (for example `http://127.0.0.1:8080/pre/fix` or `/pre/fix/`) is preserved with trailing `/` characters stripped so `client.base_url` is canonical without a trailing slash (`http://127.0.0.1:8080` or `http://127.0.0.1:8080/pre/fix`).
- **Default timeouts and `ClientTimeout` validation:** `httpx2`'s default is 5.0 s for every phase, whereas `pachinko`'s default `--request-timeout-ms` is 30,000 ms (30 s); a 5 s read timeout would turn every service `408 request_timeout` into a client-side `TransportTimeoutError`. Therefore:
  - `ClientTimeout(connect: float | None = 5.0, read: float | None = 35.0, write: float | None = 10.0, pool: float | None = 5.0)` (`DEFAULT_TIMEOUT = ClientTimeout()`).
  - **`ClientTimeout` validates on construction in `__post_init__`**, raising `InvalidArgumentError` if any non-`None` phase is a `bool`, not `int | float`, non-finite (`NaN`/`inf`), or `<= 0`. Passing `None` for an individual field disables that phase's timeout.
  - Passing a positive finite `int | float` to `PachinkoClient(..., timeout=...)` constructs `ClientTimeout(connect=v, read=v, write=v, pool=v)` (rejecting `bool`, non-finite, or `<= 0` with `InvalidArgumentError`).
  - The 35.0 s read timeout gives a 5 s margin above the service's 30 s default so `408` replies arrive cleanly while still bounding hung connections.
  - All service limits and timers (`--lease-ttl-ms`, `--sweep-ms`, `--request-timeout-ms`, `--shutdown-grace-ms`, `--max-batch-rows`, `--max-payload-bytes`, `--max-body-bytes`, `--max-pull-batch`) are operator-configurable and unexposed; the client never hard-codes them as invariants, and callers running against longer `--request-timeout-ms` pass a larger `ClientTimeout(read=...)`.
- **`trust_env`, proxies, and redirects:** Defaults to `trust_env=False` (when `http_client is None`) so ambient `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` variables never hijack loopback or cluster traffic and `tests/test_pact.py`'s proxy-environment test passes through the real `PachinkoClient`. Callers opt in with `trust_env=True`. **`follow_redirects=False` is passed on every HTTP request** (both owned and caller-supplied `httpx2.AsyncClient` instances), so a supplied client configured with `follow_redirects=True` can never follow a `307` and repeat a `PUT`/`POST`.
- **Caller-supplied `http_client`:** Allowed via keyword-only `http_client: httpx2.AsyncClient | None = None` (for shared pools, custom TLS/CA bundles, or custom `httpx2.AsyncBaseTransport`).
  - **`timeout` CAN be combined with `http_client`** (and defaults to `DEFAULT_TIMEOUT` with its 35.0 s read timeout): `PachinkoClient` passes `timeout=self._httpx_timeout` and `follow_redirects=False` on **every request** through a supplied `http_client`, preventing a supplied `httpx2.AsyncClient()` from silently keeping `httpx2`'s 5.0 s read timeout.
  - Passing a non-`None` `trust_env` alongside `http_client` raises `InvalidArgumentError` because `trust_env` is an `httpx2.AsyncClient` construction-time setting that cannot be overridden per request.
  - `PachinkoClient` does **not** close a caller-supplied `http_client` on `__aexit__`.
  - Requests through a supplied `http_client` pass the absolute URL `f"{self._base_url}{route_path}"` (honouring `base_url` and any path prefix regardless of `http_client.base_url`), whereas an owned `httpx2.AsyncClient` is constructed with `base_url=self._base_url` and receives relative `route_path` (e.g. `"/healthz"`).
  - If a supplied `http_client` is already closed (`is_closed` is `True`) at `__aenter__` or is closed later before or during a request, `PachinkoClient` raises `ClientClosedError` (never letting `httpx2`'s bare `RuntimeError` escape).
- **Lifecycle states and shielded close cancellation:**
  - `NEW` (constructed, not yet entered): calling any route method or entering `hold_lease` raises `ClientClosedError`. `__aenter__` checks `http_client.is_closed` (if supplied, raising `ClientClosedError` without transitioning to `OPEN`), otherwise opens the owned `httpx2.AsyncClient` (if any) and transitions to `OPEN`.
  - `OPEN`: route methods and `hold_lease` operate normally; calling `__aenter__` a second time raises `InvalidArgumentError`. `__aexit__` closes an owned `httpx2.AsyncClient` inside `with anyio.CancelScope(shield=True):`, transitions to `CLOSED`, and never suppresses exceptions. Following the same cancellation rule as `hold_lease`, when the `async with` body **returned normally** (`exc_type is None`), `__aexit__` calls **`await anyio.lowlevel.checkpoint_if_cancelled()`** immediately after the shielded close exits so a late outer cancellation or `anyio.fail_after` deadline arriving during `aclose()` is delivered on both `asyncio` and `trio`; when the body **raised an exception** (`exc_type is not None`), `__aexit__` skips `checkpoint_if_cancelled()` and lets the body's exception propagate unchanged.
  - `CLOSED`: calling any route method, entering `hold_lease`, or re-entering `async with` raises `ClientClosedError` without touching the transport.

### 7. Public API surface

Every symbol exported in `pachinko_client.__all__` is listed below. Per [decision 0017](0017-module-boundaries-with-tach.md), `tach.toml` `[[interfaces]] expose` contains **only** the exact names `pachinko_client.cli` imports and uses at runtime (no type-only or unused imports that would fail Ruff `F401`); each exposed symbol is added to `expose` in the ticket that first imports it in `cli.py`, while every other symbol stays in `__all__` and out of `expose`.

| Public name | Kind | Ticket (`__all__`) | Ticket (`tach.toml` `expose`) | Runtime use in `cli.py` |
| --- | --- | --- | --- | --- |
| `__version__` | `str` | existing | existing | Printed by `--version` and `version` |
| `PachinkoClient` | class (async CM) | 03 | 03 | Instantiated by the shared CLI runner |
| `ClientTimeout` | frozen dataclass | 03 | No | — |
| `DEFAULT_TIMEOUT` | `ClientTimeout` constant | 03 | No | — |
| `LeaseId` | frozen value object | 03 | No | — |
| `encode_payload` | function `(bytes) -> str` | 03 | 05 | Encodes `pull` and `lease` record payloads to canonical base64 JSON |
| `decode_payload` | function `(str) -> bytes` | 03 | 08 | Decodes `publish-batch` JSONL row payloads (raising `InvalidArgumentError`) |
| `HealthStatus` | frozen dataclass | 03 | No | — (attributes read inline) |
| `ReadinessStatus` | frozen dataclass | 03 | No | — (attributes read inline) |
| `PachinkoError` | base exception | 03 | 03 | Caught by shared CLI runner and key type of `ERROR_EXIT_CODES` |
| `ClientClosedError` | exception | 03 | No | — (falls into unexpected exit `1` fallback) |
| `InvalidArgumentError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `2`) |
| `TransportError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `10`) |
| `TransportTimeoutError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `11`) |
| `ProtocolError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `12`) and `isinstance` check for `status_code` |
| `RefusalError` | exception | 03 | 03 | `isinstance` check to format `code`, `status_code`, and `message` |
| `BadRequestError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `20`) |
| `EqualRankError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `21`) |
| `LeaseNotActiveError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `22`) |
| `LeaseNotYoursError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `23`) |
| `RecordNotHeldError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `24`) |
| `MarkConflictError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `25`) |
| `TooManyRowsError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `26`) |
| `PayloadTooLargeError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `27`) |
| `BodyTooLargeError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `28`) |
| `NotReadyError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `29`) |
| `RequestTimeoutError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `30`) |
| `PullTimeoutError` | exception | 03 | 03 | `ERROR_EXIT_CODES` entry (exit `31`) and `isinstance` check for `consumer_id` |
| `PublishOutcome` | `StrEnum` | 04 | No | — (`.value` read inline) |
| `PulledRecord` | frozen dataclass | 05 | No | — |
| `Batch` | frozen dataclass | 05 | No | — (mypy narrows `else` branch after `isinstance(result, NoPocket)`) |
| `NoPocket` | frozen dataclass | 05 | 05 | `isinstance(result, NoPocket)` dispatch for exit `4` vs batch JSON |
| `PullResult` | `TypeAlias = Batch \| NoPocket` | 05 | No | — |
| `Mark` | `StrEnum` | 05 | No | — |
| `HeldRecord` | frozen dataclass | 05 | No | — |
| `Lease` | frozen dataclass | 05 | No | — (narrowed via `if lease is None:`) |
| `MarkResult` | frozen dataclass | 06 | No | — (`.expires_at` read inline) |
| `RenewResult` | frozen dataclass | 07 | No | — (`.expires_at` read inline) |
| `PocketFate` | `StrEnum` | 07 | No | — |
| `ReleaseResult` | frozen dataclass | 07 | No | — (`.pocket.value` and `.lease_id.value` read inline) |
| `PublishRecord` | frozen dataclass | 08 | 08 | Instantiated per JSONL input row for `publish_batch` |
| `BatchPublishOutcome` | `StrEnum` | 08 | 08 | `BatchPublishOutcome.EQUAL_RANK in result.outcomes` check for exit `6` |
| `BatchPublishResult` | frozen dataclass | 08 | No | — (`.outcomes` read inline) |
| `LeaseHoldPolicy` | frozen dataclass | 09 | No | — |
| `DEFAULT_LEASE_HOLD_POLICY` | `LeaseHoldPolicy` constant | 09 | No | — |
| `HeldLease` | read-only handle class | 09 | No | — |
| `LeaseLostError` | exception | 09 | No | — |
| `LeaseReleaseError` | exception | 09 | No | — |

Tickets 04, 06, 07, and 09 add no CLI imports and therefore do not modify `tach.toml` `expose`; ticket 03 adds its 19 symbols alongside `__version__`, ticket 05 adds `NoPocket` and `encode_payload`, and ticket 08 adds `PublishRecord`, `BatchPublishOutcome`, and `decode_payload`.

#### `PachinkoClient` methods and Ruff `PLR0913` / `PLR0917` parameter counts

Every method has at most 5 parameters (excluding `self`) and at most 5 positional parameters, requiring zero Ruff suppressions under `ruff.toml`:

```python
@property
def base_url(self) -> str: ...
async def healthz(self) -> HealthStatus: ...
async def readyz(self) -> ReadinessStatus: ...
async def publish(
    self,
    pocket_key: str,
    record_key: str,
    rank: int,
    payload: bytes,
) -> PublishOutcome: ...
async def publish_batch(
    self,
    records: Sequence[PublishRecord],
) -> BatchPublishResult: ...
async def pull(self, consumer_id: str, limit: int) -> PullResult: ...
async def get_lease(self, consumer_id: str) -> Lease | None: ...
async def ack(
    self,
    lease_id: LeaseId | str,
    consumer_id: str,
    record_key: str,
) -> MarkResult: ...
async def nack(
    self,
    lease_id: LeaseId | str,
    consumer_id: str,
    record_key: str,
) -> MarkResult: ...
async def renew(
    self,
    lease_id: LeaseId | str,
    consumer_id: str,
) -> RenewResult: ...
async def release(
    self,
    lease_id: LeaseId | str,
    consumer_id: str,
) -> ReleaseResult: ...
def hold_lease(
    self,
    lease_id: LeaseId | str,
    consumer_id: str,
    *,
    task_group: TaskGroup,
    initial_expires_at: int | None = None,
    policy: LeaseHoldPolicy = DEFAULT_LEASE_HOLD_POLICY,
) -> AbstractAsyncContextManager[HeldLease]: ...
```

| Method | Parameters (excluding `self`) | Positional | Keyword-only |
| --- | --- | --- | --- |
| `PachinkoClient.__init__` | `4` | `1` | `3` |
| `healthz` | `0` | `0` | `0` |
| `readyz` | `0` | `0` | `0` |
| `publish` | `4` | `4` | `0` |
| `publish_batch` | `1` | `1` | `0` |
| `pull` | `2` | `2` | `0` |
| `get_lease` | `1` | `1` | `0` |
| `ack` | `3` | `3` | `0` |
| `nack` | `3` | `3` | `0` |
| `renew` | `2` | `2` | `0` |
| `release` | `2` | `2` | `0` |
| `hold_lease` | `5` | `2` | `3` |

### 8. Held-lease helper

#### `LeaseHoldPolicy` and parameter validation

Renew/release timing and the injectable sleep are grouped in a public frozen dataclass **`LeaseHoldPolicy`** (5 fields, keeping `hold_lease` within Ruff `PLR0913`'s 5-argument limit with zero suppressions):

```python
@dataclass(frozen=True, slots=True)
class LeaseHoldPolicy:
    renew_interval: float = 30.0
    renew_attempt_timeout: float = 10.0
    renew_retry_delays: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)
    release_timeout: float = 5.0
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep

DEFAULT_LEASE_HOLD_POLICY: LeaseHoldPolicy = LeaseHoldPolicy()
```

**`LeaseHoldPolicy` validates every field on construction in `__post_init__`** (raising `InvalidArgumentError`), and `hold_lease.__aenter__` validates open state (`ClientClosedError`) and the remaining parameters before starting any task (`InvalidArgumentError`):

| Parameter / field | Validated where | Valid values |
| --- | --- | --- |
| `lease_id` | `hold_lease.__aenter__` | `LeaseId` or 36-char hyphenated lower-case UUID `str` (`re.fullmatch`) |
| `consumer_id` | `hold_lease.__aenter__` | Non-empty strict-UTF-8 `str` |
| `initial_expires_at` | `hold_lease.__aenter__` | `None`, or `int` (reject `bool` and `float`) `>= 0` |
| `policy` | `hold_lease.__aenter__` | `LeaseHoldPolicy` instance (default `DEFAULT_LEASE_HOLD_POLICY`) |
| `policy.renew_interval` | `LeaseHoldPolicy.__post_init__` | `int \| float` (reject `bool`), finite and `> 0` (default `30.0`) |
| `policy.renew_attempt_timeout` | `LeaseHoldPolicy.__post_init__` | `int \| float` (reject `bool`), finite and `> 0` (default `10.0`) |
| `policy.renew_retry_delays` | `LeaseHoldPolicy.__post_init__` | `tuple` of `int \| float` (reject `bool`), each finite and `>= 0` (default `(1.0, 2.0, 4.0, 8.0, 16.0)`; `()` means 0 retries / 1 attempt) |
| `policy.release_timeout` | `LeaseHoldPolicy.__post_init__` | `int \| float` (reject `bool`), finite and `> 0` (default `5.0`) |
| `policy.sleep` | `LeaseHoldPolicy.__post_init__` | Callable taking `float` and returning an `Awaitable[None]` (default `anyio.sleep`) |

#### Task group, startup, shielded renewal, and structured concurrency (satisfies decision 0012)

`hold_lease` **takes the caller's `task_group: anyio.abc.TaskGroup`** (required keyword-only parameter), satisfying [decision 0012](0012-structured-concurrency.md) ("Every concurrent task lives inside an `anyio` task group (`anyio.create_task_group()`) owned by the caller") literally without superseding 0012 or editing `AGENTS.md`. The caller must pass an active task group enclosing the `async with` block.

Mechanical guarantees across both `asyncio` and `trio`:

1. `__aenter__` validates open state and parameters, creates `renew_scope = anyio.CancelScope()` (**initially unshielded, `shield=False`**), and launches `_renew_loop` via **`await task_group.start(_renew_loop)`**.
2. `_renew_loop` enters its `try: ... finally: renew_done.set()` block and calls `task_status.started()` immediately before any sleep or HTTP call. Returning from `task_group.start` guarantees `_renew_loop` is executing inside its `try` / `finally` with `renew_scope` armed and `renew_done.set()` guaranteed on exit.
3. **If `task_group.start` raises** (including `Cancelled` when the caller's scope is already cancelled on entry, or `RuntimeError` for a closed `task_group`), `__aenter__` propagates the exception directly **without waiting on `renew_done` and without sending `release`**. Specifically, if the caller is already cancelled on entry, the body never runs, `__aexit__` does not run, and no release is sent (the lease lapses after `--lease-ttl-ms` unless the caller releases it explicitly).
4. **Delayed shielding and zero checkpoints after `start` returns:** Immediately after `await task_group.start(_renew_loop)` returns — synchronously, with **no `await` and no checkpoint** before entering the `try` / `body_scope` that guards the caller's body (or returning `held` from `__aenter__`) — `__aenter__` sets **`renew_scope.shield = True`**.
   - **Why this exact order:** Measured on both `asyncio` and `trio`, setting `renew_scope.shield = True` *before* `task_group.start` returns **hangs** when startup is cancelled; keeping `shield=False` during startup lets startup cancellation finish cleanly, while setting `renew_scope.shield = True` immediately after `start` returns prevents cancellation of the caller's `task_group` from silently halting lease renewals while the body is draining in-flight work inside its own shielded scope. Because there is zero checkpoint after `start`, `__aexit__` is guaranteed to run and end `_renew_loop` via `renew_scope.cancel()`.
5. `_renew_loop` runs inside `renew_scope` and catches **any `Exception`** internally (never catching `BaseException`), never raising an application error into `task_group` and never calling `task_group.cancel_scope.cancel()`. Sibling tasks in the caller's `task_group` keep running undisturbed.
6. The body runs inside `body_scope = anyio.CancelScope()`.
7. On `__aexit__` (return, exception, or cancellation), `hold_lease` runs cleanup inside `with anyio.CancelScope(shield=True):`: first cancel `renew_scope` (which ends `_renew_loop` even though `renew_scope.shield` is `True`) and await `renew_done.wait()` (guaranteeing no helper task outlives the `async with`), then run the bounded `release` (unless skipped below).
8. **Pending outer cancellation delivery:** When the body returned normally or was cancelled by `body_scope`, `__aexit__` calls **`await anyio.lowlevel.checkpoint_if_cancelled()`** immediately **after** the shielded cleanup block exits and **before** returning normally or raising `LeaseLostError` or `LeaseReleaseError`. On both `asyncio` and `trio`, outer cancellation that arrived during shielded cleanup is not delivered automatically when the shield ends, so this checkpoint ensures outer cancellation still wins over normal return, `LeaseLostError`, and `LeaseReleaseError`. When the body raised a non-cancellation exception (`body_exc`), `__aexit__` **skips** `checkpoint_if_cancelled()` and re-raises `body_exc` unchanged (with `add_note(...)` for any `renew_error` or `release_error`), so a late outer cancellation arriving during cleanup never replaces the caller's real exception.

#### What `hold_lease` yields and what the body must not do

`hold_lease` **only holds an existing lease** obtained from `pull` or `get_lease`; it never calls `pull`. It yields **`HeldLease`**, a read-only handle with four properties and **no methods**:

- `held.lease_id: LeaseId` — the held lease's validated id;
- `held.consumer_id: str` — the consumer id;
- `held.expires_at: int | None` — seeded from `initial_expires_at` and updated after every successful `renew`;
- `held.release_result: ReleaseResult | None` — `None` while the `async with` block is active, populated with the `ReleaseResult` (`pocket` fate and `lease_id`) once `__aexit__`'s exit release succeeds, and `None` if exit release was skipped or failed/timed out.

`HeldLease` does **not** expose `ack`, `nack`, or `release` methods — callers call `client.ack(...)` and `client.nack(...)` directly and read `held.release_result` after the `async with` block exits — keeping ticket 09 dependent only on ticket 07 and independent of ticket 06.

**Do not call `client.release(...)` on a held lease inside the body:** `hold_lease` owns the lease's exit release. If the body calls `client.release(...)` itself anyway:

- if a background `renew` fires before the body exits, it receives `409 lease_not_active` and cancels the body with `LeaseLostError(cause=LeaseNotActiveError(...))` (skipping exit release; `held.release_result` remains `None`);
- otherwise, when the body exits normally, `__aexit__`'s release receives `409 lease_not_active` and raises `LeaseReleaseError(cause=LeaseNotActiveError(...), timed_out=False)` (`held.release_result` remains `None`).

#### Renew cadence and test injection

- Renew cadence is an explicit **`policy.renew_interval`** (default `30.0` s; never derived by comparing `expires_at` against the local wall clock, because the service's clock is anchored monotonic and `--lease-ttl-ms` is unexposed). **`_renew_loop` sleeps `renew_interval` before its first `renew` call**, avoiding a redundant immediate HTTP round trip after a fresh `pull`.
- Each renewal cycle has retry count `len(policy.renew_retry_delays)` (`5` retries -> `6` total attempts at defaults) and overall finite duration bound `(1 + len(delays)) * renew_attempt_timeout + sum(delays)`. At the defaults (`renew_interval = 30.0`, `renew_attempt_timeout = 10.0`, `renew_retry_delays = (1.0, 2.0, 4.0, 8.0, 16.0)`):
  - Fast-failure outage tolerance (e.g. instant `ConnectError`): `1 + 2 + 4 + 8 + 16 = 31.0 s`, riding out a ~31 s network blip instead of abandoning the lease after ~2 s.
  - Worst-case renewal cycle bound (all 6 attempts stall to `10.0 s`): `6 * 10.0 + 31.0 = 91.0 s`.
  - Wait plus worst-case failing cycle: `30.0 + 91.0 = 121.0 s` against the service's default `--lease-ttl-ms` of `300,000 ms` (`300 s`), leaving `179 s` of headroom — and a single stalled connection aborted at `10.0 s` and retried after `1.0 s` recovers at ~`41 s` with ~`259 s` remaining.
  - Callers running against a shorter operator-configured `--lease-ttl-ms` must lower `renew_interval`, `renew_attempt_timeout`, and/or `renew_retry_delays` so `renew_interval + (1 + len(delays)) * renew_attempt_timeout + sum(delays)` stays well below `--lease-ttl-ms / 1000`.
- Timing is injected via **`policy.sleep`** (default `anyio.sleep`), used for both `renew_interval` waits and `renew_retry_delays` backoff, so ticket 09's tests drive renewal deterministically with a hand-written fake async sleep (no mocks per [decision 0011](0011-banned-imports-and-no-mocks.md)) and zero wall-clock sleeps.

#### Failed renew, bounded renew retry, and release on exit

- **Renew retry and per-attempt finite deadline (the single MVP exception to no-automatic-retry):** Because `renew` is fenced by `lease_id` and idempotent, `_renew_loop` retries **only `TransportError`** (including `TransportTimeoutError`) and **`RequestTimeoutError`** (408), up to `len(policy.renew_retry_delays)` additional attempts (default **5 retries, 6 total attempts**), sleeping each consecutive delay in `policy.renew_retry_delays` (default `1.0`, `2.0`, `4.0`, `8.0`, `16.0` s) via `policy.sleep`.
  - Because `ClientTimeout(read=None)`, a supplied `http_client`, a 35 s read timeout, a 30 s service 408, or a trickling HTTP response would otherwise leave an attempt unbounded or starve retries, **each individual renew attempt** runs inside its own finite `anyio` deadline: `with anyio.move_on_after(policy.renew_attempt_timeout) as attempt_scope:` (default **`10.0`** s).
  - If `attempt_scope.cancelled_caught` is `True` (while `renew_scope` was not cancelled), that attempt timed out: `_renew_loop` turns it into a **retryable** `TransportTimeoutError(f"Lease renew attempt exceeded {policy.renew_attempt_timeout}s deadline")` (with `__cause__ = None`) and retries after the next delay in `renew_retry_delays` if retries remain.
  - The overall finite bound for one renewal cycle follows directly from the policy: `(1 + len(delays)) * renew_attempt_timeout + sum(delays)` (`91.0 s` at defaults).
  - If any attempt succeeds, `held.expires_at` updates and normal `renew_interval` pacing resumes.
- **Fatal renew failures (exhaustive rule):** **Every `Exception` that is not retryable is fatal immediately** — including every non-retryable `PachinkoError` (such as `LeaseNotActiveError`, `LeaseNotYoursError`, `BadRequestError`, `BodyTooLargeError`, `NotReadyError`, `ProtocolError`, `ClientClosedError`) **and any unexpected `Exception`** raised by a caller-supplied `http_client` hook or custom `sleep`. Any retryable error (`TransportError`, `TransportTimeoutError` including `attempt_scope` expiry, or `RequestTimeoutError`) becomes fatal once all `1 + len(policy.renew_retry_delays)` attempts fail, with the last attempt's exception as `cause`.
- **Action on fatal renew failure:** `_renew_loop` records `renew_error = LeaseLostError(lease_id=..., consumer_id=..., cause=last_exc)`, calls `body_scope.cancel()`, and returns cleanly without raising into `task_group`.
- **Release on exit:** After `_renew_loop` finishes, exit `release` is skipped **only** when `isinstance(renew_error.cause, (LeaseNotActiveError, LeaseNotYoursError))` (the two refusals proving the lease already ended or is not owned). In every other case, `hold_lease` sends `self.release(lease_id, consumer_id)` inside `with anyio.CancelScope(shield=True):` and `with anyio.move_on_after(policy.release_timeout):` (default **`5.0`** s, matching the service's 5 s default `--shutdown-grace-ms`). On success, `held.release_result` is set to the returned `ReleaseResult`. Timeout produces `LeaseReleaseError(lease_id=..., consumer_id=..., cause=None, timed_out=True)`; any `Exception` from `release` (never catching `BaseException` / `Cancelled` — covering any `PachinkoError`, such as `LeaseNotActiveError` if the lease silently lapsed or the body released it, as well as any unexpected `Exception` from a caller-supplied `http_client` hook or transport) produces `LeaseReleaseError(lease_id=..., consumer_id=..., cause=exc, timed_out=False)`.

#### Exception precedence and `ExceptionGroup`

At the **`async with client.hold_lease(...)` boundary**, `hold_lease` never wraps exceptions in an `ExceptionGroup` (because `_renew_loop` catches its own errors and returns cleanly; a caller-raised `ExceptionGroup` propagates unchanged):

| Body exit | Background renew (`renew_error`) | Exit release (`release_error`) | Outcome at `async with hold_lease` |
| --- | --- | --- | --- |
| Returned normally | None | None | Normal return (after `checkpoint_if_cancelled()`); `held.release_result` is populated |
| Returned normally | None | `LeaseReleaseError` | Raises `LeaseReleaseError` (`from cause` when `cause` is set), unless `checkpoint_if_cancelled()` raises pending outer `Cancelled` |
| Returned or cancelled by `body_scope` | `LeaseLostError` | None or skipped | Raises `LeaseLostError` (`from cause`), unless `checkpoint_if_cancelled()` raises pending outer `Cancelled` |
| Returned or cancelled by `body_scope` | `LeaseLostError` | `LeaseReleaseError` | Raises `LeaseLostError` (`from cause`), adding `release_error` via `add_note(...)`, unless `checkpoint_if_cancelled()` raises pending outer `Cancelled` |
| Raised `body_exc` (non-cancellation) | None | None | Re-raises `body_exc` unchanged (skips `checkpoint_if_cancelled()` so late outer cancellation during cleanup does not replace `body_exc`); `held.release_result` is populated |
| Raised `body_exc` (non-cancellation) | None | `LeaseReleaseError` | Re-raises `body_exc` unchanged, adding `release_error` via `add_note(...)` (skips `checkpoint_if_cancelled()`) |
| Raised `body_exc` (non-cancellation) | `LeaseLostError` | None or `LeaseReleaseError` | Re-raises `body_exc` unchanged, adding `renew_error` (and `release_error` if any) via `add_note(...)` (skips `checkpoint_if_cancelled()`) |
| Outer cancellation (`Cancelled` during body, or arriving during shielded cleanup after normal return or `body_scope` cancellation) | Any | Any | Outer cancellation propagates unchanged (directly if body was cancelled, or via `checkpoint_if_cancelled()` after shielded bounded cleanup finishes) |

**At the caller's enclosing `task_group` boundary:** Because `hold_lease` runs inside the caller's `async with anyio.create_task_group() as tg:`, any exception (`LeaseLostError`, `LeaseReleaseError`, or `body_exc`) that the caller allows to **escape `async with tg:`** is wrapped in an `ExceptionGroup` by `anyio`'s task group on both `asyncio` and `trio`. Callers either catch unwrapped exceptions **inside** `async with tg:` around `async with client.hold_lease(...)`, or catch outside `async with tg:` with Python 3.11's `except* LeaseLostError:`.

#### Lost-batch recovery

Weighing the two wire paths in `http-api.md` ("Routes", lost-batch paragraph):

- **`GET /consumers/{consumer_id}/lease` (`get_lease`):** returns `lease_id` and the entire held set with marks, or `None` (204) if no lease is active; never claims a new pocket and does not change under T46, but **does not extend the lease**.
- **`POST /consumers/{consumer_id}/pull` with `{"limit": 0}`:** extends the lease and returns `lease_id`, but returns **no held records**, and at `2df967e` (before T46) **claims a queued pocket under a new lease** if the consumer held none.

**Decision:** Lost-batch recovery is the **caller's responsibility** (not done inside `hold_lease`) whenever `pull` raises **`PullTimeoutError`** (`408`), any **`TransportError`/`TransportTimeoutError`**, or **`ProtocolError`** (such as a proxy `502`/`504` after the pull applied or a malformed `200` batch body). **`client.get_lease(consumer_id)`** is the primary recommended recovery mechanism documented on `pull` and `hold_lease`. Because `get_lease` does not extend the lease and `hold_lease` waits `renew_interval` before its first renew, a caller recovering a lease **must call `client.renew(...)` first** (inside `try:` so a `LeaseNotActiveError` from an already-lapsed lease does not escape `tg` and cancel sibling tasks), and handle `LeaseLostError` and `LeaseReleaseError`:

```python
async with anyio.create_task_group() as tg:
    lease = await client.get_lease(consumer_id)
    if lease is not None:
        try:
            renewed = await client.renew(lease.lease_id, consumer_id)
            async with client.hold_lease(
                lease.lease_id,
                consumer_id,
                task_group=tg,
                initial_expires_at=renewed.expires_at,
            ) as held:
                ...
        except LeaseNotActiveError:
            # Lease lapsed between get_lease and renew; nothing left to hold.
            ...
        except LeaseLostError:
            # Background renewal failed; held records must not be assumed settled.
            ...
        except LeaseReleaseError:
            # Exit release failed or timed out; lease will lapse on the service.
            ...
        else:
            # Pocket fate is available on held.release_result after exit.
            fate = held.release_result
```

`client.pull(consumer_id, limit=0)` remains supported as a secondary lease-extension tool with a docstring warning about the pre-T46 pocket-claiming hazard when no lease is held.

### 9. CLI conventions

The CLI (`pachinko-client`, implemented in `src/pachinko_client/cli.py`, the sole `anyio.run` caller per [decision 0012](0012-structured-concurrency.md) and isolated from `import pachinko_client` per [decision 0007](0007-typer-out-of-library-import.md)) preserves `--version` and `version` output unchanged and adds one command per route. The existing help and usage guarantees in [`docs/specs/client.allium`](../specs/client.allium) (`HelpContent`, `UnknownCommandErrorContent`, and `ColourOptOut`) still hold, while `--help` and bare no-argument output also list the new shared root options and route commands.

#### Shared options, root callback, and `click`-free context passing

To keep every CLI command at or below Ruff's 5-parameter limit (`PLR0913` / `PLR0917`) with zero suppressions and without importing `click` (which is not a declared runtime dependency in `pyproject.toml`, enforced by `tach check-external`), the shared options live on the **root `@app.callback()`**:

- Invocation shape: `pachinko-client [--base-url URL] [--timeout FLOAT] [--trust-env|--no-trust-env] <command> [ARGS...]` (or with `PACHINKO_BASE_URL` in the environment).
- Root callback `main(ctx: typer.Context, *, version: bool = False, base_url: str | None = None, timeout: float | None = None, trust_env: bool = False) -> None`:
  - `--version` (`is_eager=True`): unchanged; prints version and exits `0` before inspecting other options.
  - `--base-url TEXT` (`envvar="PACHINKO_BASE_URL"`): `--base-url` overrides `PACHINKO_BASE_URL`. The root callback does **not** reject a missing `base_url`, so `pachinko-client version` and `--version` still work with no base URL set.
  - `--timeout FLOAT` (optional; when omitted, the CLI does **not** pass the `timeout` argument to `PachinkoClient(...)` at all — letting the constructor apply its `DEFAULT_TIMEOUT` default with 35.0 s read timeout without exposing `DEFAULT_TIMEOUT` to `cli.py` or accepting `timeout=None`; when provided, passes that `float`, setting all four timeout phases to that value).
  - `--trust-env / --no-trust-env` (default `--no-trust-env`).
  - `main` stores a private `_CliOptions(base_url=base_url, timeout=timeout, trust_env=trust_env)` in **`ctx.obj`** (using `typer.Context` from the declared `typer` dependency; `click` is never imported). Each route command receives `ctx: typer.Context` as one parameter and passes it to a shared `_require_cli_options(ctx)` helper, which checks that `base_url` is present and non-empty (printing `{"error": "invalid_argument", "message": "<detail>"}` to stderr with empty stdout and exiting **`2`** if missing or empty).
- **No output-format option in MVP:** every route command always writes single-line UTF-8 JSON to stdout.

#### Commands, input formats, parameter counts, and stdout JSON

`healthz` and `readyz` are **separate commands** (matching the one-command-per-route rule and avoiding flag-dependent schemas/exit codes). Payloads in `pull` and `lease` JSON output are encoded via `pachinko_client.encode_payload` (canonical padded base64 strings, binary-safe and lossless).

| Command | Arguments and options (besides root shared options) | Params (pos / kw-only) | Stdout JSON |
| --- | --- | --- | --- |
| *(root callback `main`)* | `ctx`, `--version`, `--base-url`, `--timeout`, `--trust-env / --no-trust-env` | `5` (`1` / `4`) | *(dispatches to command)* |
| `version` | *(none)* | `0` (`0` / `0`) | `pachinko-client <version>` (plain text, unchanged) |
| `healthz` | `ctx` | `1` (`1` / `0`) | `{"ok": true}` |
| `readyz` | `ctx` | `1` (`1` / `0`) | `{"ready": true}` or `{"ready": false, "message": "<text>"}` |
| `publish` | `ctx`, `POCKET_KEY`, `RECORD_KEY`, `--rank INT` (required), `--payload-file PATH` (default `-` for binary stdin) | `5` (`3` / `2`) | `{"outcome": "<created\|new_key\|superseded\|stale>"}` |
| `publish-batch` | `ctx`, `--input PATH` (file path, or `-` for stdin; default `-`) | `2` (`1` / `1`) | `{"outcomes": ["<created\|new_key\|superseded\|stale\|equal_rank>", ...]}` |
| `pull` | `ctx`, `CONSUMER_ID`, `--limit INT` (default `1`) | `3` (`2` / `1`) | `{"outcome": "batch", "lease_id": "<uuid>", "pocket_key": "...", "expires_at": <int>, "records": [{"record_key": "...", "rank": <int>, "payload": "<base64>"}]}` or `{"outcome": "no_pocket"}` |
| `lease` | `ctx`, `CONSUMER_ID` | `2` (`2` / `0`) | `{"lease": {"lease_id": "<uuid>", "pocket_key": "...", "expires_at": <int>, "records": [{"record_key": "...", "rank": <int>, "payload": "<base64>", "mark": "<unsettled\|acked\|nacked>"}]}}` or `{"lease": null}` |
| `ack` | `ctx`, `LEASE_ID`, `CONSUMER_ID`, `RECORD_KEY` | `4` (`4` / `0`) | `{"expires_at": <int>}` |
| `nack` | `ctx`, `LEASE_ID`, `CONSUMER_ID`, `RECORD_KEY` | `4` (`4` / `0`) | `{"expires_at": <int>}` |
| `renew` | `ctx`, `LEASE_ID`, `CONSUMER_ID` | `3` (`3` / `0`) | `{"expires_at": <int>}` |
| `release` | `ctx`, `LEASE_ID`, `CONSUMER_ID` | `3` (`3` / `0`) | `{"pocket": "<queued\|idle>", "lease_id": "<uuid>"}` |

Every CLI callback and command has at most 5 parameters and at most 5 positional parameters (zero `PLR0913` / `PLR0917` suppressions).

- **`publish` payload rules:** Takes its payload through **one binary-safe option**, `--payload-file PATH` (default `-`). Passing `-` reads raw bytes from `sys.stdin.buffer.read()` so arbitrary non-UTF-8 bytes round-trip byte for byte; passing any other path reads raw bytes via `Path(path).read_bytes()`. No separate inline-text `--payload` flag is offered (keeping one unambiguous binary-safe option within Ruff's 5-argument limit). If `PATH` is missing, a directory, or unreadable (`OSError`), the CLI prints `{"error": "invalid_argument", "message": "<detail>"}` naming the path and OS reason on stderr (empty stdout) and exits `2`.
- **`publish-batch` input rules:** Reads **JSON Lines (NDJSON)** (one JSON object per non-blank line) in binary mode, decodes UTF-8 strictly, decodes each row's `"payload"` using `pachinko_client.decode_payload` (sharing ticket 03's single canonical base64 codec with zero duplication), and **buffers all rows in memory** before sending one `POST /records` request. **No client-side row count cap** is enforced (the service enforces its operator-configured `--max-batch-rows` with `413 too_many_rows`). Any of the following prints `{"error": "invalid_argument", "message": "<detail>"}` on stderr (empty stdout), sends zero requests, and exits **`2`**:
  - `--input PATH` is missing, a directory, or unreadable (`OSError`);
  - invalid UTF-8 bytes in the input stream;
  - any non-blank line is invalid JSON, is not a JSON object, is missing any required key (`pocket_key`, `record_key`, `rank`, `payload`), contains an unknown extra key, has a wrong field type (non-`str` key or payload, `bool` or non-`int` `rank`), fails `PublishRecord` validation, or fails `decode_payload` canonical base64 validation (the message names the 1-based line number);
  - the input contains zero non-blank lines.

#### Error output and exit codes

Data outcomes (`readyz` not ready, `pull` `no_pocket`, `lease` none, `publish-batch` with `equal_rank` rows) write JSON to **stdout** and nothing to stderr. Client/wire/CLI-input errors write nothing to stdout and write a single JSON object to **stderr**:

- Service refusal (`RefusalError`): `{"error": "<code>", "status_code": <int>, "message": "<text>"}` (plus `"consumer_id": "<id>"` on `PullTimeoutError`).
- Transport failure: `{"error": "transport_timeout" | "transport_error", "message": "<detail>"}`.
- Protocol error: `{"error": "protocol_error", "status_code": <int>, "message": "<detail>"}`.
- Validation, missing base URL, unreadable input file, or malformed batch input: `{"error": "invalid_argument", "message": "<detail>"}`.
- Unexpected internal error (exit `1` fallback, including any unclassified `PachinkoError` or unhandled exception): `{"error": "internal_error", "message": "<detail>"}`.
- Typer CLI syntax errors (unknown command, missing positional argument) keep Typer's standard stderr output and exit `2`.

One shared mapping table (`ERROR_EXIT_CODES`) in `cli.py` assigns every classified error class its exit code alongside each data outcome:

| Exit code | Class / condition | Library outcome or exception | Stream |
| --- | --- | --- | --- |
| `0` | Success | `HealthStatus`, `ReadinessStatus(ready=True)`, `PublishOutcome`, `BatchPublishResult` (no `equal_rank` rows), `Batch`, `Lease`, `MarkResult`, `RenewResult`, `ReleaseResult` | stdout |
| `1` | Unexpected internal error | Unclassified exception fallback (including `ClientClosedError`, which `cli.py` does not import) | stderr (`internal_error`) |
| `2` | Usage / invalid argument / input error | Typer usage error, missing `--base-url`/`PACHINKO_BASE_URL`, `InvalidArgumentError`, unreadable `--payload-file`/`--input`, malformed CLI batch input | stderr (`invalid_argument` or Typer usage) |
| `3` | Data outcome: service not ready | `ReadinessStatus(ready=False, ...)` (`readyz`) | stdout |
| `4` | Data outcome: no pocket available | `NoPocket` (`pull`) | stdout |
| `5` | Data outcome: no active lease | `None` (`get_lease` 204) | stdout |
| `6` | Data outcome: batch had `equal_rank` row(s) | `BatchPublishResult` with at least one `BatchPublishOutcome.EQUAL_RANK` | stdout |
| `10` | Transport error (non-timeout; recover-first on `pull`) | `TransportError` | stderr |
| `11` | Transport timeout (recover-first on `pull`) | `TransportTimeoutError` | stderr |
| `12` | Protocol / malformed response error (recover-first on `pull`) | `ProtocolError` | stderr |
| `20` | Refusal: `bad_request` (400) | `BadRequestError` | stderr |
| `21` | Refusal: `equal_rank` (409) | `EqualRankError` | stderr |
| `22` | Refusal: `lease_not_active` (409) | `LeaseNotActiveError` | stderr |
| `23` | Refusal: `lease_not_yours` (403) | `LeaseNotYoursError` | stderr |
| `24` | Refusal: `record_not_held` (404) | `RecordNotHeldError` | stderr |
| `25` | Refusal: `mark_conflict` (409) | `MarkConflictError` | stderr |
| `26` | Refusal: `too_many_rows` (413) | `TooManyRowsError` | stderr |
| `27` | Refusal: `payload_too_large` (413) | `PayloadTooLargeError` | stderr |
| `28` | Refusal: `body_too_large` (413) | `BodyTooLargeError` | stderr |
| `29` | Refusal: `not_ready` (503, non-`readyz`) | `NotReadyError` | stderr |
| `30` | Refusal: `request_timeout` (408, non-`pull`) | `RequestTimeoutError` | stderr |
| `31` | Refusal: `request_timeout` on `pull` (408; recover-first) | `PullTimeoutError` | stderr |

### 10. Drift policy

- **Single-pin discipline:** `pachinko-client` builds strictly against one full 40-character SHA of `BiscuitBin/pachinko` (`quint-spec`). Moving the pin happens only through a dedicated re-pin ticket that adds a new decision record (never editing accepted records), updates [docs/terminology.md](../terminology.md), updates `docs/specs/*.allium` first ([decision 0015](0015-allium-specs-and-spec-gate.md)), and updates code, Pact interactions, and `respx2` tests together.
- **T51:** Absorbed at `2df967e`; pre-T51 wire shapes fail closed with `ProtocolError`.
- **T46 (`nothing_claimed`):** Not landed at `2df967e`; fails closed with `ProtocolError` if seen unexpectedly today. Because `PullResult = Batch | NoPocket` is already a discriminated union, absorbing T46 adds `NothingClaimed` without breaking existing `isinstance(result, Batch)` checks.
- **T48 and T52:** No wire change; client already enforces signed 64-bit ranks and the 11-row refusal map.
- **T60 (`PUT /records/{*name}`, key rules, `InvalidRecordName`, `pocket_key` on ack/nack):** Not landed at `2df967e`, with open upstream details. Single publish stays `PUT /pockets/{pocket_key}/records/{record_key}`, and **`ack` and `nack` do NOT take `pocket_key` in the MVP** (`ack(lease_id, consumer_id, record_key)` and `nack(lease_id, consumer_id, record_key)`). Taking a `pocket_key` parameter before the wire accepts it would either fail with T54's `400 bad_request` if sent or silently discard caller input and mislead callers into assuming service validation. When T60 lands, a re-pin ticket moves single publish, adopts settled key rules and any new refusal code, and adds `pocket_key` to `ack`/`nack` according to T60's final ruling.

### 11. Out of scope for MVP

- **Authentication and TLS settings beyond `httpx2` defaults:** `pachinko` has no authentication, TLS, or rate limiting at `2df967e` (`http-api.md`); callers behind a TLS proxy can pass a configured `http_client`.
- **A synchronous Python API:** The library is `anyio`-native ([decision 0012](0012-structured-concurrency.md)); hiding event loops inside the library would violate the ban on `anyio.run` outside `cli.py` and double the API surface.
- **Automatic retries (outside `hold_lease`'s renew loop):** Only publish has an upstream safe-retry guarantee after `408`; retrying `pull` or `release` blindly loses state, so callers own retry policy for route methods.
- **Reading superseded records and dead letters:** No route in `http-api.md` exposes them at `2df967e` (`http-api.md`, "Not exposed").
- **Provider verification of Pact files:** Consumer contracts write to gitignored `/pacts/` per [decision 0008](0008-pact-contract-testing.md); contract delivery and provider verification against `BiscuitBin/pachinko` are deferred to a post-MVP follow-up.

## Consequences

- Tickets 02–10 share one unambiguous contract covering every public symbol, CLI command, exit code, timeout, wire codec, and failure mode, with no ticket dependencies added, dropped, or re-edged, zero Ruff `PLR0913`/`PLR0917` suppressions, and [decision 0012](0012-structured-concurrency.md) preserved unchanged.
- Satisfying [decision 0012](0012-structured-concurrency.md) by borrowing the caller's `anyio.abc.TaskGroup` avoids hidden task groups and keeps sibling tasks running, at the cost that callers must pass an enclosing `task_group` and either catch `LeaseLostError`, `LeaseReleaseError`, and body exceptions inside that `task_group` or handle `ExceptionGroup` via `except*` outside it (because `anyio`'s task group wraps any exception escaping it on both backends).
- Callers recovering a lost batch via `get_lease` (after `PullTimeoutError`, a `TransportError`/`TransportTimeoutError`, or a `ProtocolError` on `pull`) must call `renew` inside `try:` before entering `hold_lease`, because `get_lease` does not extend the lease and `hold_lease` waits `renew_interval` before its first renew.
- Shared CLI options (`--base-url`, `--timeout`, `--trust-env`) precede the subcommand (`pachinko-client [OPTIONS] COMMAND [ARGS...]`), and `publish` takes its payload through `--payload-file PATH` (default `-` for binary stdin) with no inline text flag, keeping every command at or below 5 parameters without importing `click`.
- Re-pinning to `2df967e` absorbs T51 immediately before any client code is written, avoiding throwaway pre-T51 parsers and Pact interactions for `ack`, `nack`, and `release`; tickets 06, 07, and 10 must read their affected checkboxes against Section 1's change table.
- Absorbing T46 or T60 requires an explicit future re-pin ticket once those changes land on `BiscuitBin/pachinko`; T60's `pocket_key` on `ack`/`nack` will require a signature update (keyword-only or `0.x` breaking change depending on T60's final ruling).
