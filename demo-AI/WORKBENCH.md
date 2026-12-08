# Evidence workbench

Open [Evidence workbench](http://127.0.0.1:3100/workbench) in Mission Control. Ask for a deliverable such as “Draft a getting-started checklist based on this documentation and README. Cite each requirement and call out missing information.” The server reads the selected sources, sends excerpts to the selected model account(s), and returns the answer, source links and responding provider/model. Download the plain-text result to keep it. Goals, fetched text and reports are not stored in a server-side workbench history.

See the [verification record](WORKBENCH-VERIFICATION.md) for what was exercised with live public sources, a real disposable database, and mocked provider accounts.

## Local setup

From `demo-AI/`, copy `.env.example` to `.env` and restrict it to your account (`chmod 600 .env` on Unix). Use a trusted terminal to generate and save **three different** values in that file:

- `API_TOKEN` — generate with `openssl rand -hex 32`. This signs you in, not a model.
- `BRIDGE_TOKEN` — generate another random value, even if not running a bridge.
- `WORKBENCH_VAULT_KEY` — use `openssl rand -base64 32`. Generate **once**, keep the exact value and back it up separately from the DB. Do not copy it into the console or the frontend environment.

For a research-only trial set `ENABLE_SCHEDULER=false` in `.env`; there is no need to run the separate delivery loops. The example SQLite database is persisted in the Compose `agent_data` volume. Start the stack with:

```bash
docker compose --env-file .env -f agent/docker-compose.yml up -d --build
```

Ports 3100 and 8080 bind to loopback. Sign in with `API_TOKEN`; no provider key is needed to open the UI. For a minimal native run instead, install `agent/requirements.txt` in a Python 3.12/3.13 environment. From `agent/`, launch `ENABLE_SCHEDULER=false LEGACY_MISSION_ENABLED=false uvicorn app.main:app --env-file ../.env --host 127.0.0.1 --port 8080`. In another terminal run `npm ci && npm run dev -- -H 127.0.0.1` from `company-console/` (Node 22+). Native SQLite paths are relative to the backend working directory. Workbench research doesn't schedule deliveries, invoke a CLI, edit code, push to Git, or deploy.

## First task

1. In **Credential vault**, save a **Model provider** credential. Give it a nonsecret label, select its actual issuer and enter its API key. The model field shows a default; use your account’s exact text model ID if different. Click **Verify**. This performs a small billable inference, not a format/prefix guess. Saving a credential is not proof of compatibility. A subscription, console login, organization identifier, or key for another service isn't interchangeable with an inference API key.
2. Optionally add more model credentials, including multiple accounts for the same provider. Nothing in the vault is implicitly eligible for a task. Select the permitted accounts in preference order (up to eight). The first successful account answers; an unavailable, unauthorized, rate-limited or incompatible selection can fall back **only to another selection for this run**. A structured provider refusal stops the run. There is no cheapest-model optimization, capability guarantee or automatic key spraying.
3. Paste a **public HTTP(S) URL**, or choose repositories. **Saved & company repositories** includes your saved names and recognized GitHub remotes from the existing shared product/OSS registries. It doesn't disclose local paths, embedded credentials or arbitrary remote URLs. Save `owner/repo` or its GitHub HTTPS URL; duplicates collapse case-insensitively. A saved name isn't a permission grant.
4. For a GitHub user token, choose **GitHub connection** in the vault. Prefer a fine-grained token limited to the intended repositories with read-only metadata and contents, authorized for the organization if required. Under **Browse GitHub connection**, load one connection and page through **Next page**; selections persist across pages and connections. The directory uses GitHub's `/user/repos` (30 per page), not the first page of public repos for a username. Visibility depends on that user token’s scopes/SSO. Installation tokens and GitHub Enterprise/custom hosts are not supported. An explicitly supplied private name can use its authorized connection without requiring it to be publicly visible.
5. Select up to three repositories, optionally alongside the URL. Check the connection next to each: **Public · no token** for anonymous access, otherwise the chosen GitHub credential. Enter a goal, review who may see its data, then **Generate answer**. Every selected model fallback may receive private excerpts. For a confidential run, select only the approved account(s). Reports are plain text and citations are model-generated; review the linked evidence.

## Model compatibility

Supported workbench protocols and example default models in this version:

- OpenAI Chat Completions: `gpt-5.4-mini`.
- OpenRouter Chat Completions: `openai/gpt-5.4-mini`. The broker may use downstream providers subject to your OpenRouter account/model policies. It is not a guarantee of inference at a single downstream host.
- Groq's OpenAI-compatible chat endpoint: `openai/gpt-oss-20b`.
- Google Gemini Developer API `generateContent`: `gemini-3.5-flash-lite` (short model ID, no `models/` prefix). A Vertex AI service credential is different.
- Anthropic Messages: `claude-sonnet-4-6`, **only if** the server administrator intentionally enables direct Anthropic access (`DISABLE_ANTHROPIC_API=false` in native runtime). The standard Compose/VM profile keeps its existing hard disable. The option is hidden when disabled.

Server-fixed HTTPS endpoints receive only their own explicitly bound keys. No user-supplied model base URLs, SDK credentials, headers, cookies, hidden environment fallback, tool calls, or OpenAI Responses-only models. Verification and generation share the protocol/response parser. The model field identifies the requested model on the successful account, not proof of an upstream alias’s underlying weight version. Model catalogues, billing, region and account access can change; verify on the intended account.

## Vault and bounded integrations

The workbench stores AES-256-GCM ciphertext in its own SQL tables; each encryption uses a new nonce and authenticates owner, credential ID, purpose, provider and model. The encryption key is separate from the DB, operator and provider keys. Metadata (labels, repo names, model IDs) is not encrypted. API responses contain metadata, not values; there is no reveal, export-secret, arbitrary-header or model-readable vault endpoint. Delete removes a record from active use; revoke a compromised key **at the issuer**. Historical backups and already-started upstream requests aren't revoked by deletion.

GitHub credentials work only with fixed GitHub read endpoints. Provider credentials authenticate inference/verification only. Other API keys are storage-only unless a purpose-specific integration exists. A password or PostgreSQL URI can optionally be used for one administrator-bound read check:

- Set `WORKBENCH_POSTGRES_TARGET=postgresql://workbench_reader@db.example.org:5432/reports` on the **server** (no password, URI parameters or fragment). Configure a dedicated least-privilege SCRAM role and valid server certificate. Optionally set `WORKBENCH_POSTGRES_CA_FILE` to a trusted CA file, mounted in the container if applicable; otherwise the OS CA bundle is used. Use a current libpq with `require_auth` and `sslcertmode` support.
- The UI names the target and asks to **Test database connection**. A stored DB URI must match that exact host/port/user/database; percent-encode reserved characters in its password. A stored password has no destination of its own. The server builds the connection arguments itself, requires TLS `verify-full` and SCRAM, sets read-only transactions and a statement timeout, and executes only `SELECT 1`. Results are pass/fail, never data, connection strings or server errors. No target configured means no test. There is no SQL prompt, saved arbitrary endpoint, or database access from the model. This check is independent of the agent's operational `DATABASE_URL`.

For team use, follow [named operator provisioning and private data-plane setup](deploy/vm/PRODUCTION.md). The business registries remain shared. Workbench credentials and personally saved repo names are scoped by stable authenticated operator **name**; do not recycle names for different people. Viewers and worker tokens cannot use workbench integrations. The development shared token represents one shared identity, not multi-user isolation. The console uses an HttpOnly, SameSite=Strict session cookie scoped to its operator proxy, secure outside loopback; the browser never needs to retrieve stored integration keys. Use HTTPS or loopback over a protected tunnel, and keep the API behind the same access boundary. Do not log request bodies, authorization headers or cookies in reverse proxies.

Provision `WORKBENCH_VAULT_KEY` from a deployment-managed secret, not source control. Secure DB backups **and** a separate key backup. If the key is lost, affected records must be re-entered. There is no built-in online rekey/multiple-master-key facility: to rotate, coordinate downtime, revoke/delete and recreate credentials under the new key; keep historical backup/key recovery under separate access controls. Legacy global approval secrets and bridge/environment keys are not silently imported into an operator’s vault. Production approval secrets continue to use GCP Secret Manager. The legacy dev JSON store encrypts on next secret read/write with a separate owner-only local key; old copies/backups may still contain plaintext and the local host can read both files.

## Research boundaries and operating limits

- One public URL, up to three GitHub README/metadata sources. No recursive crawl, search engine, browser JavaScript, form submission, login, web automation, arbitrary file reader, shell, target scanning, or repository clone. Text-only HTML/Markdown/plain pages, standard ports, at most three redirects, revalidated and IP-pinned at every hop. Non-public and mixed DNS answers, HTTPS downgrades, userinfo, recognized credential-bearing query parameters, TLS errors, compressed or oversized pages are rejected. A valid DNS hostname and certificate are required for HTTPS. Don't supply secrets in goals, URLs, source files or metadata; this isn't a general-purpose DLP scanner.
- Public responses are limited to 256 KiB; the GitHub README is a 32 KiB prefix, not a complete repository review. Each source read has a 10-second budget. Up to 4,000 characters per source are placed in the model prompt. Source text is untrusted data; there is no model tool channel and output is not executed or rendered as raw HTML.
- The application bounds attempts, output and simultaneous external requests (one per identity, eight total per process). Model calls are synchronous; a timed-out client request may still complete or incur charges. Quotas, per-account spending caps, retention and data residency at model vendors are the operator’s responsibility. For multiple replicas, use shared ingress rate limits and normal egress network controls; the in-process concurrency/cooldown limits are not cluster-wide.
- If an upstream fails, nothing is represented as a successful report. Correct the key/model, billing/permissions, source URL or repository selection and retry. Verification does not certify future availability or output correctness.
