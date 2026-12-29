# The contract with `pachinko`

`pachinko-client-pachinko.json` is a [Pact](https://docs.pact.io/) V4 contract. It holds every kind of request that `pachinko-client` sends to the `pachinko` service, and the reply it needs to each. The service can be tested and developed against it without this client.

The file is generated from `tests/contract.py` by `just pact`. Do not edit it by hand. [Decision 0022](../docs/decisions/0022-committed-pact-contract.md) says why it is here.

## Get the file

Take it at a commit, so that a change here never breaks a build there by surprise:

```text
https://raw.githubusercontent.com/BiscuitBin/pachinko_client/<commit>/pacts/pachinko-client-pachinko.json
```

## Set up the provider states

Each interaction names the states it needs, in order. Before a verifier sends the interaction's request, the service has to be brought into them:

| State | Parameters | Setting it up | Returns |
| --- | --- | --- | --- |
| `the queue is empty` | `max_body_bytes` (optional) | Start a new service. With `max_body_bytes`, start it with `--max-body-bytes` at that value, else with its default flags. | |
| `records are queued` | `records` | Publish the array in order as the JSON body `{"records": [...]}` of `POST /records`. | |
| `a consumer holds a lease` | `consumer_id`, `limit` | Send `POST /consumers/{consumer_id}/pull` (`consumer_id` percent-encoded as one segment) with JSON body `{"limit": limit}`. The answer is a batch; fail if it is not, or if it has more than `limit` records. | `lease_id`: the batch's lease id |
| `a held record is marked` | `consumer_id`, `pocket_key`, `record_key`, `mark` | Ack (`acked`) or nack (`nacked`) the record under the consumer's lease, whose id is in `GET /consumers/{consumer_id}/lease` (`consumer_id` percent-encoded as one segment). Fail if there is none. | |
| `the lease is released` | `consumer_id` | Release the consumer's lease, found the same way (`consumer_id` percent-encoded as one segment). Fail if there is none. Keep the `lease_id` returned by `a consumer holds a lease`. | |

- **Every interaction begins with `the queue is empty`.** A pull takes the front pocket of the whole queue, so a record left over from one interaction changes the next. No route clears the queue or changes a flag, so the verifier needs control of the service: a new process, or a new queue behind the same listener, for each interaction.
- **Return `lease_id`.** The service makes up its lease ids, so a request that names a lease from these states, still held or already released, has the path `/leases/${lease_id}/...`, and the verifier fills in what the state returned. A state-change endpoint returns it as a JSON object; a later state such as `the lease is released` must not drop or overwrite it.
- **Every other state can be set up over HTTP,** with requests the service already answers. No test hook is needed.

## What is matched, and what is not

- A `lease_id` in a reply is matched as a hyphenated lower-case UUID, `expires_at` as an integer, and a refusal's `message` as any text. Everything else is matched exactly, payloads and ranks included.
- The order of the service's checks is part of the contract: where a later check exists, the request for a refusal would fail that one too.
- Two things the client relies on cannot be written in a Pact contract. A release answers with the id of the lease it ended. And `.` and `..` segments in a path arrive as `%2E` and `%2E%2E`, and mean themselves; verifiers rewrite such paths before they send them.
- What happens over several requests is left to the service's own tests: lapses, what a mark does when the lease ends, and that a refused request changes nothing.
