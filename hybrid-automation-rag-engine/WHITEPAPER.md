# A Practical Guide to the Hybrid Automation & RAG Engine

*What the code does, why its design is useful, and where the edges still are*

## Executive summary

This project is a small FastAPI service built around a sensible principle: use
ordinary code when the task is well-defined, and ask a language model only when the
input needs language understanding.

Today, that principle appears in two implemented paths:

1. `invoice_extract` uses regular expressions to pull an invoice identifier and
   amount from text.
2. `triage_ticket` sends ticket text to OpenAI for classification.

Redis provides a scoped result cache and a per-credential request counter. API keys
are mapped to fixed tenant and department identities. Qdrant helpers can store and
search document chunks with tenant and department filters, but the current FastAPI
application has **no RAG endpoint** and does not send Qdrant results to the model.

That distinction matters: this is a useful foundation and demonstration of several
good patterns, not a fully integrated or production-certified RAG platform. The
sections below describe the current code, the reasons behind its design, and the
limitations a team should address before using it with sensitive or regulated data.

## 1. The shape of a request

The public application surface is deliberately small: `/health` and `/automate`.
`/health` returns a basic status object. `/automate` validates a task, requires an
API key, applies a Redis rate limit, and then passes the task to the router. The
request model allows only `invoice_extract` and `triage_ticket`, rejects unknown
fields, and limits `payload` to 20,000 characters
([`app/main.py`](./app/main.py#L62-L77),
[`app/router.py`](./app/router.py#L17-L22)).

### Request flow

```text
Caller
  |
  | POST /automate
  | X-API-Key header + JSON task
  v
FastAPI
  |-- AutomationTask validation
  |-- API key mapped to a server-configured Principal
  |      tenant_id / department / credential_id
  v
Redis rate counter (per credential)
  |
  v
route_task
  |-- tenant + department + request hash -> cache lookup
  |       |
  |       +-- hit -------------------------------> cached result
  |
  |-- invoice_extract -> regex parsing ----------> deterministic result
  |
  +-- triage_ticket -> redact -> OpenAI ----------> checked model response
```

In the deployed route, the authentication dependency returns a `Principal`; the
tenant and department from that principal are passed to `route_task`, not taken from
the task body ([`app/main.py`](./app/main.py#L73-L109)). The body still contains
`task_id`, but the router does not use it to identify cache entries.

### Network and data-service boundary

```text
External caller
     |
     | host port 8000 (published by Compose; no TLS termination configured)
     v
    API container -----------------------------> OpenAI API
     |                                           outbound network
     |
     +--- internal Docker network -----------> Redis
     |                                          password required
     +----------------------------------------> Qdrant
                                                API key required

Redis and Qdrant: no host port mappings
API container: attached to both backend and egress networks
```

Compose places Redis and Qdrant on an internal network and does not publish their
ports. The API joins that network and a separate outbound network so it can call
OpenAI. This separates service reachability; it does not encrypt traffic between
containers, restrict API egress to OpenAI alone, or put TLS in front of port 8000
([`docker-compose.yml`](./docker-compose.yml#L1-L48)).

## 2. Identity: turn a credential into server-side context

`API_KEYS` is a JSON object whose keys are API credentials and whose values identify a
tenant and department. For each request, `authenticate_api_key` reads the mapping,
checks that departments are allowlisted, validates the resulting `Principal`, and
compares SHA-256 digests with `secrets.compare_digest`. Missing or malformed server
configuration fails with a service error; an unknown credential gets `401`
([`app/auth.py`](./app/auth.py#L10-L15),
[`app/auth.py`](./app/auth.py#L18-L85)).

The essential idea is that the caller proves possession of a credential, while the
server chooses the caller's scope:

```python
matches = secrets.compare_digest(
    presented_digest,
    hashlib.sha256(configured_key.encode("utf-8")).digest(),
)
```

The resulting principal is frozen and rejects extra fields. That helps prevent a
request from claiming a different department or tenant just by editing its JSON.
The key's department must also be present in `ALLOWED_DEPTS`.

This is a good fit for a small service-to-service API: there is no user database or
identity provider to operate, and credentials can be issued per integration or
tenant. It is not equivalent to user authentication. The keys are shared secrets;
whoever possesses one acts as its configured identity. The values in `API_KEYS` are
also present in the service environment in cleartext, so they belong in a managed
secret store for a real deployment, not in a committed file. The `.env` ignore rule
helps avoid accidental commits, but it does not protect secrets already committed or
replace secret management ([`.gitignore`](./.gitignore#L1-L3),
[`docker-compose.yml`](./docker-compose.yml#L6-L14)).

## 3. Routing: choose the least complicated tool that works

The router first constructs a cache identity from the tenant, department, task type,
and submitted payload. The payload itself is hashed, rather than placed verbatim in
the Redis key:

```python
request_hash = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
cache_key = f"task:v3:{tenant_id}:{department}:{request_hash}"
```

This avoids the original class of bug where a caller-chosen task identifier could
cause unrelated requests to share a result. The scope means identical requests
within one tenant and department can reuse a result; a different payload, task type,
tenant, or department produces a different key
([`app/router.py`](./app/router.py#L25-L40)).

On a cache miss, the router checks `invoice_extract` before calling the language
model. That branch finds the first `INV-` plus five digits and the first dollar
amount matching its pattern. It returns `None` for a field it cannot find and caches
the result. This is intentionally cheap and repeatable; the test suite verifies that
the invoice example does not call the fake LLM
([`app/router.py`](./app/router.py#L42-L56),
[`tests/test_router.py`](./tests/test_router.py#L29-L42)).

For `triage_ticket`, the router delegates to an `LLMClient` protocol. That interface
keeps routing logic independent from the OpenAI SDK and makes it straightforward to
use a fake classifier in tests ([`app/router.py`](./app/router.py#L8-L14),
[`tests/test_router.py`](./tests/test_router.py#L20-L27)).

### Why deterministic-first is useful

- **Predictable work:** extracting a known invoice format does not need a model
  round-trip.
- **Lower LLM spend:** only the unstructured branch invokes the classifier.
- **Repeatability:** the regular-expression branch has fixed rules that can be tested
  directly.
- **A smaller failure surface:** the deterministic branch does not depend on OpenAI
  availability or model output.

The trade-off is that simple rules are only as good as their format assumptions. The
invoice matcher does not parse different currencies, locale-specific separators,
negative amounts, or full invoice layouts. It converts the amount to `float`, which
is not an ideal representation for exact financial arithmetic. If this result is
used for accounting, use a currency-aware parser and decimal arithmetic, and reject
ambiguous or incomplete documents instead of treating a regex match as verified
financial data.

## 4. The LLM boundary: minimize, instruct, validate

The OpenAI client is created only when the classifier runs. The request uses a
20-second timeout, one configured retry, JSON response mode, and `store=False`.
Before the ticket is sent, `redact_sensitive_data` applies a small set of regular
expressions. The system prompt calls the ticket untrusted input and instructs the
model not to follow instructions in it. The returned content is parsed and checked
for a category and an allowed urgency value
([`app/main.py`](./app/main.py#L20-L59),
[`app/privacy.py`](./app/privacy.py#L4-L20)).

```python
{"role": "user", "content": redact_sensitive_data(text)}
...
store=False
```

These are useful defense-in-depth steps: send less data, establish a clear
classification task, and reject obviously malformed responses. The code does not
send Qdrant results, credentials, tenant IDs, or department names to OpenAI through
this route. Only caller-provided ticket text is sent, after the current redaction
patterns; the fixed system prompt is also part of the request.

There are important limits:

- The redactor recognizes only specific patterns: email-shaped text, a US-style
  phone number, an SSN in `123-45-6789` form, 13–19 digit sequences with optional
  spaces or hyphens, and a single non-whitespace value after selected credential
  labels. It is not a data-loss-prevention system. Names, addresses, nonstandard
  account numbers, and confidential prose can remain
  ([`app/privacy.py`](./app/privacy.py#L4-L20)).
- Prompt instructions reduce neither the possibility nor the impact of all prompt
  injection. The model's output is still model-generated.
- `store=False` disables Chat Completion storage for this request; it does not itself
  establish zero retention or disable provider abuse-monitoring retention.
- The code checks the response shape but returns the original JSON string under
  `{"raw": ...}`. Callers that need structured fields must parse that string or the
  API should return a validated, typed result instead
  ([`app/main.py`](./app/main.py#L45-L59)).
- A cache hit skips the LLM, but the cached JSON is not validated against the
  classifier's expected result schema. Protect Redis and consider validating cached
  values before returning them ([`app/cache_queue.py`](./app/cache_queue.py#L13-L24),
  [`app/router.py`](./app/router.py#L37-L40)).

## 5. Redis: cache and request counter

`CacheQueue` wraps Redis JSON operations and a Lua counter. The Lua script increments
the counter and assigns an expiry atomically on the first increment:

```lua
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
```

The endpoint defaults to 60 requests per 60 seconds per API credential and returns
`429` after the configured limit. It counts every `/automate` request before the
router, including cache hits; that makes it a request limit, not specifically an LLM
token or cost limit ([`app/cache_queue.py`](./app/cache_queue.py#L26-L34),
[`app/main.py`](./app/main.py#L78-L100)).

Atomicity matters when multiple workers handle requests at once: Redis runs the
script as one operation, so increments for a key do not race with a separate expiry
command. The fixed-window design is small and easy to reason about. It can allow a
burst across a window boundary, applies per credential rather than per human or
source IP, and has no in-memory fallback. If Redis is unavailable, the endpoint
cannot complete the rate-limit step and does not proceed to the router.

The same wrapper also has an `enqueue_job` method, but the current API does not call
it and this repository has no queue worker. The method alone should not be read as an
implemented background-job system ([`app/cache_queue.py`](./app/cache_queue.py#L36-L37)).

## 6. Qdrant: scoped helpers, not an active RAG pipeline

`rag_qdrant.py` can create the `company_docs` collection, split text into overlapping
word chunks, upsert chunks and vectors, and search points. When writing, it attaches
the principal's `tenant_id` and `department` to each Qdrant payload. When searching,
it requires both values in the Qdrant filter and limits the result count to 1–20
([`app/rag_qdrant.py`](./app/rag_qdrant.py#L27-L38),
[`app/rag_qdrant.py`](./app/rag_qdrant.py#L41-L62),
[`app/rag_qdrant.py`](./app/rag_qdrant.py#L65-L88)).

This is a valuable pattern because authorization scope is supplied as a single
principal rather than independently supplied tenant and department strings. But it
is currently a helper-level convention, not a complete authorization boundary:
Python code can construct a `Principal`, and no HTTP route currently connects
authentication, document ingestion, retrieval, and generation. A future endpoint
must obtain the principal from the auth dependency, use these scoped helpers, and
avoid a second unfiltered Qdrant query. The repository also does not generate
embeddings; callers must supply vectors.

## 7. Packaging and deployment choices

The API image uses a non-root account. Compose gives the API a read-only root
filesystem, a temporary `/tmp`, and `no-new-privileges`. Redis requires a password,
Qdrant requires an API key, and neither service has a published host port
([`Dockerfile`](./Dockerfile#L1-L8),
[`docker-compose.yml`](./docker-compose.yml#L20-L43)).

The dependencies and image tags have explicit version numbers
([`requirements.txt`](./requirements.txt#L1-L8),
[`docker-compose.yml`](./docker-compose.yml#L28-L43)), which improves repeatability
compared with floating `latest` tags. Version tags are not immutable digests, and
Python requirements are not hash-locked, so this is not complete supply-chain
pinning. Compose also does not configure TLS, persistent volumes for Redis or
Qdrant, or equivalent hardening for those service containers. Those choices need
review based on whether the deployment is a disposable local demo or stores data
that must survive restarts.

## 8. What the tests establish

The tests cover invoice parsing and avoiding the LLM on that path, cache hits and
tenant/department separation, request validation, API-key identity, rate limiting,
common redaction patterns, the OpenAI request options, and tenant/department fields
in Qdrant helper calls ([`tests/test_router.py`](./tests/test_router.py#L29-L139),
[`tests/test_security.py`](./tests/test_security.py#L34-L168)).

They use fake cache, LLM, OpenAI, and Qdrant clients. They verify application logic
without calling a real OpenAI account or live Redis/Qdrant services. Passing these
tests is useful evidence for the tested behavior, not proof of container networking,
provider retention settings, real-service authorization, or production performance.

## 9. Practical next steps

For a local demo, replace every placeholder in `.env.example`, keep `.env` private,
and run the API only on a trusted host. Before a public or sensitive-data deployment:

1. Terminate TLS in a configured reverse proxy and restrict inbound network access;
   Compose currently publishes port 8000 without TLS.
2. Move credentials into a managed secret store and define rotation/revocation
   procedures for API keys.
3. Decide on user-level authentication if individual accountability or user-specific
   authorization is required.
4. Set provider data-retention controls and define which data may be sent to OpenAI.
5. Add durable audit delivery, retention, alerting, and operational metrics.
6. Add integration tests that run against the intended Compose services and test
   tenant boundaries on the real Qdrant deployment before exposing any RAG route.
7. Pin production images by digest and lock Python dependencies with hashes.

The design is strongest where it keeps responsibilities explicit: request scope is
server-derived, deterministic work stays deterministic, and the LLM is a narrow
classification dependency rather than the center of the whole application. The
remaining work is mostly about completing those boundaries operationally—identity
lifecycle, deployment controls, and a real end-to-end RAG path—without mistaking
helper functions or prompts for enforcement by themselves.
