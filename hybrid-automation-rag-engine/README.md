# Hybrid Automation & RAG Engine

This repository contains a FastAPI service with two implemented automation paths:

- `invoice_extract` parses an invoice ID and amount from submitted text.
- `triage_ticket` sends submitted ticket text to OpenAI for classification.

Qdrant storage and search helpers are present, but there is currently **no HTTP RAG
endpoint**, and the `/automate` route does not retrieve Qdrant documents or include
them in an LLM request.

For a code walkthrough, design rationale, data-flow maps, and limitations, see the
[project white paper](./WHITEPAPER.md).

## Security at a glance

The service treats API requests and their text as untrusted. `/automate` requires an
API key that the server maps to a fixed tenant and department. That identity is used
for rate limiting, cache scope, and the Qdrant helper filters.

### Request and data flow

```text
Caller
  |
  | POST /automate + X-API-Key + task
  v
FastAPI
  |-- Validate task fields (type, size, allowed fields)
  |-- X-API-Key -> API_KEYS mapping -> Principal
  |      tenant_id + department + credential_id
  |-- Increment this credential's Redis rate counter
  v
Router
  |-- Redis cache lookup, scoped by tenant + department + request hash
  |-- invoice_extract: parse locally ---------------------> response
  |-- triage_ticket: redact common sensitive patterns
  |                    |
  |                    v
  |                 OpenAI classification (store=false) --> response
  |
  +--> Application logs record outcome metadata, not request text or API keys
```

The only caller-provided data sent to OpenAI is the ticket text, after redaction; the
current route does not send Qdrant documents, caller credentials, tenant IDs, or
department names. A fixed system instruction is also included in the request. The
original task payload is still processed by the application and hashed when
constructing the cache key.

### Docker network map

```text
External caller
     |
     | host port 8000 (published by Compose; TLS is not configured here)
     v
  API container -----------------------> OpenAI API
     |                                  outbound network
     |
     +--- internal Docker network ---> Redis (password required)
     |                                Qdrant (API key required)
     |
     +--- internal-only services have no published host ports
```

The API container is attached to both the internal service network and an outbound
network so it can reach OpenAI. Redis and Qdrant are attached only to the internal
network. This is Docker network isolation, not encryption between containers.

### Qdrant helper data flow

```text
Principal
  |  (tenant_id and department come from API key configuration)
  v
upsert_chunks ----------------------> Qdrant payload includes tenant_id + dept
search_docs  -----------------------> Qdrant filter requires both tenant_id + dept

Current status: helper functions only; no public RAG route calls them.
```

If a RAG route is added, it must obtain the `Principal` from API-key authentication
and pass that principal to the helpers. Do not accept tenant or department values
from the request body as authorization.

## What each control does and why it is needed

| Control | What the code does | Why it matters | Boundary / limitation |
|---|---|---|---|
| API-key identity | `API_KEYS` maps each key to a fixed `tenant_id` and `department`; configured departments must also be in `ALLOWED_DEPTS`. SHA-256 digests are compared with `secrets.compare_digest`. | Prevents anonymous access to `/automate` and prevents the caller from selecting its own tenant or department in the request. | These are shared API credentials, not user accounts or OAuth. Anyone who obtains a key acts as that key's configured identity. |
| Input validation | `AutomationTask` permits only two task types, limits payloads to 20,000 characters, constrains task IDs, and rejects extra fields. | Reduces unexpected input shapes and bounds text submitted to the service. | A character limit is not a complete cost or content policy. |
| Redis rate limit | A Redis Lua script atomically increments a per-credential counter and sets its expiry on the first request. Defaults are 60 requests per 60 seconds. | Reduces request bursts and limits repeated LLM-triggering requests per key. | Fixed-window and per-key only. It is not a per-user or per-IP quota. Redis must be available; there is no in-memory fallback. |
| Scoped cache | Cache keys include tenant, department, and a SHA-256 hash of task type and payload. | Avoids returning a cached result across different tenants, departments, task types, or payloads. | Redis values are not application-encrypted. Protect Redis access and its host. |
| LLM data minimization | The LLM receives only the submitted ticket text, after limited pattern-based redaction. The request asks the model to treat the text as untrusted and sets `store=False`. | Reduces common accidental exposure and disables Chat Completion storage for this request. | Redaction is not comprehensive. `store=False` does not disable provider abuse-monitoring retention or establish a zero-retention agreement. |
| LLM result validation | The response must parse as JSON with a non-empty category (up to 80 characters) and urgency of `low`, `med`, or `high`. Invalid output raises an error rather than being returned as a valid result. | Keeps unexpected model output from silently entering the normal result path. | This validates shape, not whether the classification is factually correct or safe for every downstream use. |
| Qdrant scope | Helpers write tenant and department into each point and require both values in searches, using a `Principal` argument. | Gives future RAG call sites a tenant- and department-scoped retrieval path. | No RAG HTTP endpoint currently uses these helpers. The application must preserve the authenticated principal when adding one. |
| Service network | Compose publishes only the API port. Redis and Qdrant have no host port mappings and are on an internal network; both require credentials. | Reduces direct access to the data services from outside the Compose network. | An API host port is still exposed. Docker network isolation is not a substitute for host firewalling or TLS. |
| API container hardening | The API image runs as a non-root user; Compose configures a read-only root filesystem, a `/tmp` tmpfs, and `no-new-privileges`. | Limits some effects of an application compromise. | These settings are applied to the API service, not equivalently hardened Redis/Qdrant containers. |
| Secret-file exclusion | `.env` and other `.env.*` files are ignored by Git; `.env.example` remains tracked. | Helps prevent local credentials from being added to source control accidentally. | `.gitignore` does not remove secrets already committed and is not a secret manager. |
| Operational logging | Successful automation and rate-limit events log credential ID, tenant ID, task type, and mode. They do not log the API key or task text. | Provides basic operational visibility without deliberately recording request content. | Logs go to the application logger; no durable audit store, retention policy, or alerting is configured here. |

## Sensitive-data handling

`redact_sensitive_data` currently targets:

- Email-address-shaped strings.
- US phone-number-shaped strings.
- SSNs in `123-45-6789` form.
- Sequences of 13–19 digits with optional spaces or hyphens.
- A single non-whitespace value immediately after labels such as `password=`,
  `secret:`, `api_key=`, or `authorization:`.

These are pattern matches, not data-loss prevention. Names, addresses, account numbers
in other formats, confidential business text, and novel credential formats may remain.
Do not submit highly sensitive information unless your data-protection review approves
the provider and the use case. Review OpenAI account retention and data-processing
settings separately; the request's `store=False` flag is not a retention guarantee.

## Local setup

1. Copy `.env.example` to `.env`.
2. Replace every placeholder with a unique, randomly generated secret. API keys must
   be at least 32 characters. Keep `.env` private.
3. Configure `API_KEYS` as a JSON object mapping each API key to a fixed tenant and
   department. Each department must appear in `ALLOWED_DEPTS`.
4. Set `OPENAI_API_KEY` if you will use `triage_ticket`.
5. Start the services:

   ```bash
   docker compose up --build
   ```

Requests to `/automate` must include `X-API-Key` with a configured key. `/health`
does not require authentication and returns only `{"status":"ok"}`.

For a public deployment, put the API behind a TLS-terminating reverse proxy, restrict
host/network access, and use a managed secret store. Compose publishes port 8000
without configuring TLS. The credentials in `.env.example` are placeholders and must
not be used as production secrets.

## Current limitations

- API-key access is shared-secret authentication; there are no individual user
  identities, OAuth scopes, or key-management endpoints.
- The service does not currently have a RAG HTTP route. The LLM does not receive
  Qdrant results through `/automate`.
- Prompt wording and response validation do not make prompt injection impossible.
  The current classifier has no tools, but ticket text remains untrusted.
- Redaction and rate limits reduce specific risks; neither guarantees sensitive-data
  removal or prevents all cost abuse.
- Compose does not configure TLS, durable audit logging, provider zero-retention,
  image digests, or dependency hashes.
- Redis and Qdrant are protected by credentials and network placement, but the
  Compose network is not encrypted.

## Tests

Run the tests with:

```bash
python -m pytest -q
```
