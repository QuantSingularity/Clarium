# Clarium

**RegTech compliance module for KYC, AML monitoring and tamper evident auditing.**

Clarium checks identity documents, screens transactions against jurisdiction
rules, records every decision in a keyed hash chain, notifies your services by
signed webhook and gives reviewers a React admin dashboard. It runs as a Docker
Compose stack, with random secrets generated on first start.

| Capability     | Details                                                               |
| -------------- | --------------------------------------------------------------------- |
| KYC            | Document upload, local OCR, identity scoring and manual review        |
| AML            | Amount, velocity, structuring, geography and PEP rules, case workflow |
| Audit          | HMAC hash chains with integrity verification                          |
| Jurisdictions  | YAML rule files for US, GB, EU, SG and AE, reloaded without restart   |
| Notifications  | HMAC signed webhooks with retries                                     |
| Access control | Admin and service API keys with expiry and jurisdiction limits        |
| Operations     | Prometheus metrics and alerts, Docker Compose, GitHub Actions         |

## Contents

- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Security](#security)
- [API Reference](#api-reference)
- [KYC Pipeline](#kyc-pipeline)
- [AML Monitoring](#aml-monitoring)
- [Jurisdiction Rules](#jurisdiction-rules)
- [Webhooks](#webhooks)
- [Admin Dashboard](#admin-dashboard)
- [Monitoring](#monitoring)
- [Development](#development)
- [CI/CD](#cicd)
- [Integrating With Other Services](#integrating-with-other-services)
- [License](#license)

---

## Architecture

```mermaid
flowchart LR
    dash(["Admin dashboard<br/>React behind nginx :3000"])
    apps(["Your services<br/>service API key"])
    gate["FastAPI gateway :8000<br/>API keys, rate limits"]
    redis[("Redis<br/>rate counters")]
    kyc["KYC pipeline<br/>OCR, scoring, review"]
    aml["AML engine<br/>rules, PEP screening"]
    files[("Uploads volume<br/>encrypted documents")]
    engine["Rule engine<br/>limits, age gates,<br/>country lists"]
    yaml[("rules/<br/>YAML files")]
    pg[("PostgreSQL<br/>records, audit chains,<br/>webhook queue")]
    worker[["Webhook worker<br/>delivery, gauges,<br/>audit checks"]]
    hooks(["Your endpoints"])

    dash & apps --> gate
    gate --> redis
    gate --> kyc & aml
    kyc --> files
    kyc & aml --> engine --> yaml
    kyc & aml --> pg
    pg --> worker -->|HMAC signed| hooks

    classDef edge fill:#1f6feb,stroke:#58a6ff,color:#fff
    class dash,apps,hooks edge
```

A KYC or AML request writes its record, its audit event and any queued webhook in
one database transaction, so a decision is never stored without its audit entry.

### Components

| Component        | Responsibility                                                       |
| ---------------- | -------------------------------------------------------------------- |
| `frontend`       | React admin dashboard, served by nginx, which proxies `/api`         |
| `api`            | FastAPI service: authentication, rate limits, KYC, AML, rules, admin |
| `webhook-worker` | Delivers webhooks, publishes gauges and re-verifies the audit log    |
| `postgres`       | Applications, checks, audit events, webhooks and the PEP list        |
| `redis`          | Rate limit counters                                                  |
| `prometheus`     | Scrapes the API and worker (`monitoring` profile)                    |
| `alertmanager`   | Forwards alerts to your receiver (`monitoring` profile)              |

---

## Quick Start

Requires Docker 24 or later with Docker Compose v2.

```bash
git clone https://github.com/quantsingularity/Clarium
cd Clarium
make up
```

`make up` runs `scripts/init_env.sh`, which creates `.env` with random secrets,
then builds and starts the stack. Ports are bound to 127.0.0.1 only.

| Service            | URL                          |
| ------------------ | ---------------------------- |
| API (Swagger docs) | http://localhost:8000/docs   |
| Health check       | http://localhost:8000/health |
| Admin dashboard    | http://localhost:3000        |

Sign in to the dashboard with the key from `ADMIN_API_KEYS` (the part after the
colon).

| Command          | What it does                                 |
| ---------------- | -------------------------------------------- |
| `make up`        | Create `.env` if needed, build and start     |
| `make down`      | Stop the containers                          |
| `make down-v`    | Stop and delete all volumes                  |
| `make ps`        | Show container status                        |
| `make logs`      | Tail all logs (`make logs-api` for one only) |
| `make build-api` | Rebuild and restart one service              |
| `make test`      | Install test dependencies and run pytest     |

`./start.sh` offers the same with `--down`, `--down-v`, `--logs` and `--test`.

### Try the API

```bash
export KEY=$(grep '^SERVICE_API_KEYS=' .env | cut -d: -f2)

curl -X POST http://localhost:8000/kyc/submit \
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"user_id":"user_001","full_name":"Alice Johnson",
       "date_of_birth":"1990-05-15","nationality":"US",
       "document_type":"passport","document_number":"A12345678"}'

curl -X POST http://localhost:8000/kyc/upload/user_001 \
  -H "X-API-Key: $KEY" -F "file=@/path/to/passport.jpg"

curl -X POST http://localhost:8000/aml/check \
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"transaction_id":"txn_001","user_id":"user_001","amount":15000,
       "currency":"USD","source_country":"US","destination_country":"RU"}'
```

### PEP list

A new installation has an empty PEP list, so screening matches nobody until you
add entries with `POST /admin/pep`. The API logs a warning while it is empty. To
try screening with made up names, on a test system only:

```bash
docker compose exec -T postgres psql -U clarium -d clarium \
  < infra/postgres/sample_pep.sql
```

### Sanctions screening

Applicants are screened against a list you supply in OFAC's SDN CSV format.
Download `sdn.csv` and `alt.csv` from OFAC, put them in `./sanctions`, and set
`SANCTIONS_SCREENING_ENABLED=true` in `.env`. With `ENVIRONMENT=production`,
screening is always required.

While screening is required and the list is missing, unreadable, empty or older
than `SANCTIONS_MAX_AGE_HOURS`, nobody is verified automatically. The age is the
file modification time, so fetch the files again on a schedule; the API reads new
files without a restart.

To try it with made up names, on a test system only:

```bash
cp infra/sanctions/sample/*.csv sanctions/
```

A database created before screening was added needs one migration:

```bash
docker compose exec -T postgres psql -U clarium -d clarium \
  < infra/postgres/migrations/004_sanctions_screening.sql
```

### Upgrading from 0.1

```bash
./scripts/init_env.sh
docker compose up -d postgres
docker compose exec -T postgres psql -U clarium -d clarium \
  < infra/postgres/migrations/002_v0_2.sql
docker compose up -d --build
docker compose exec api python -m src.tools.rotate_keys
```

Databases created by 0.1 or an early 0.2 schema hold made up PEP entries.
Remove them once:

```bash
docker compose exec -T postgres psql -U clarium -d clarium \
  < infra/postgres/migrations/003_remove_sample_pep.sql
```

The API now runs as a non root user. If uploads fail with a permission error,
run `docker compose run --rm --user root api chown -R 10001 /app/uploads`.

---

## Configuration

Settings are read from `.env`. See `.env.example` for the full file.

### Secrets and access

| Variable               | Default    | Purpose                                                       |
| ---------------------- | ---------- | ------------------------------------------------------------- |
| `SECRET_KEY`           | generated  | Keys the audit trail. Changing it invalidates existing hashes |
| `DATA_ENCRYPTION_KEYS` | generated  | Fernet keys for data at rest, newest first. Back them up      |
| `ADMIN_API_KEYS`       | generated  | Administrator keys                                            |
| `SERVICE_API_KEYS`     | generated  | Service keys                                                  |
| `CORS_ORIGINS`         | localhost  | Allowed browser origins (ports 3000 and 5173)                 |
| `TRUSTED_PROXY_HOSTS`  | `frontend` | Proxies whose `X-Real-IP` header is believed                  |
| `METRICS_TOKEN`        | generated  | Bearer token for `/metrics`. Empty disables the endpoint      |

### Infrastructure and application

| Variable             | Default                    | Purpose                                            |
| -------------------- | -------------------------- | -------------------------------------------------- |
| `POSTGRES_USER`      | `clarium`                  | Database user                                      |
| `POSTGRES_PASSWORD`  | generated                  | Database password                                  |
| `POSTGRES_DB`        | `clarium`                  | Database name                                      |
| `DATABASE_URL`       | generated                  | Connection string used by the API and worker       |
| `REDIS_URL`          | `redis://redis:6379/0`     | Rate limit store                                   |
| `ENVIRONMENT`        | `development`              | `production` refuses mock OCR and needs an FX feed |
| `LOG_LEVEL`          | `INFO`                     | Log verbosity                                      |
| `UPLOAD_DIR`         | `/app/uploads`             | Where encrypted documents are stored               |
| `MAX_UPLOAD_SIZE_MB` | `10`                       | Upload size limit                                  |
| `RULES_DIR`          | `/app/rules/jurisdictions` | Jurisdiction rule files                            |

### KYC, AML and webhooks

| Variable                        | Default       | Purpose                                               |
| ------------------------------- | ------------- | ----------------------------------------------------- |
| `OCR_SERVICE_URL`               | `tesseract`   | `tesseract`, `mock` or an `http(s)` service           |
| `KYC_SCORE_THRESHOLD_VERIFIED`  | `0.75`        | Score needed to verify automatically                  |
| `KYC_SCORE_THRESHOLD_REVIEW`    | `0.50`        | Score below which an application is rejected          |
| `KYC_MINIMUM_AGE`               | `18`          | Minimum applicant age; a rule file can raise it       |
| `DEFAULT_JURISDICTION`          | `US`          | Used when a request names none                        |
| `AML_REQUIRE_KYC`               | `true`        | Require `user_id` and flag customers not verified     |
| `AML_AMOUNT_THRESHOLD`          | `10000`       | USD fallback when a rule file has no reporting limit  |
| `AML_VELOCITY_WINDOW_MINUTES`   | `60`          | Velocity window                                       |
| `AML_VELOCITY_MAX_TRANSACTIONS` | `10`          | Transactions allowed per window                       |
| `AML_HIGH_RISK_SCORE`           | `0.70`        | Total score that flags a transaction                  |
| `FX_RATES_URL`                  | empty         | Live rate feed; empty uses a fixed table              |
| `FX_MAX_AGE_HOURS`              | `48`          | Oldest rates accepted from the feed                   |
| `WEBHOOK_MAX_RETRIES`           | `3`           | Total delivery attempts                               |
| `WEBHOOK_RETRY_BACKOFF_SECONDS` | `30`          | First retry delay, doubled each time                  |
| `WEBHOOK_TIMEOUT_SECONDS`       | `10`          | Request timeout                                       |
| `WEBHOOK_ALLOWED_PRIVATE_HOSTS` | empty         | Internal hosts that webhooks may target               |
| `RULES_REQUIRE_APPROVAL`        | unset         | Require rule sign-off; unset means only in production |
| `ALERT_WEBHOOK_URL`             | empty         | Where Alertmanager posts alerts                       |
| `AUDIT_VERIFY_INTERVAL_SECONDS` | `900`         | How often the worker verifies the audit log           |
| `SANCTIONS_SCREENING_ENABLED`   | `false`       | Screen applicants; always on in production            |
| `SANCTIONS_LIST_DIR`            | `./sanctions` | Folder holding `sdn.csv` and `alt.csv`                |
| `SANCTIONS_MAX_AGE_HOURS`       | `72`          | Older lists are treated as unusable                   |

---

## Security

| Area            | Protection                                                        |
| --------------- | ----------------------------------------------------------------- |
| Authentication  | `X-API-Key` on every request except `/health` and the API docs    |
| Authorization   | Two roles, `admin` and `service`, with per key jurisdictions      |
| Data at rest    | Fernet encryption of personal data, documents and webhook secrets |
| Audit integrity | HMAC-SHA256 hash chains with keyed head rows                      |
| Uploads         | File signature check, size limit, encrypted on disk               |
| Outbound calls  | Webhooks to private or reserved addresses are refused             |
| Abuse           | Per IP rate limits                                                |
| Network         | Compose binds every published port to 127.0.0.1                   |

`/metrics` uses its own bearer token instead of an API key.

### Authentication

| Role    | Can call                                                            |
| ------- | ------------------------------------------------------------------- |
| service | KYC submit, upload and status; AML check; rule reads and checks     |
| admin   | Everything, including queues, reviews, audit, webhooks and PEP list |

Keys are `name:key[:JUR+JUR][:YYYY-MM-DD]`. The admin name is recorded as the
actor in the audit trail, so give each reviewer their own.

- **Jurisdiction:** a service key only works in its listed jurisdictions (the
  default one if none are listed). `X-Jurisdiction` can narrow the choice, not
  escape it. A key with several that names none gets all of them, strictest
  result wins. A customer's KYC jurisdiction is always applied to their
  transactions. A service key cannot see KYC records outside its own (404) or
  screen transactions for those customers (403).
- **Expiry and rotation:** `scripts/new_api_key.sh service payments US+GB 90`
  adds a key that works for 90 days. Old keys keep working until removed or
  expired. Restart the API after changing `.env`.

### Data protection

Names, dates of birth, document numbers, OCR results, reviewer notes, webhook
secrets and uploaded documents are encrypted with `DATA_ENCRYPTION_KEYS`.
**Back these keys up: data cannot be recovered without them.** Reviewers
download documents through the dashboard, and each download is logged.

To rotate: put a new Fernet key first in `DATA_ENCRYPTION_KEYS`, restart, run
`docker compose exec api python -m src.tools.rotate_keys`, then remove the old key.

Not encrypted by the application: user and transaction IDs, amounts, countries,
IP addresses, PEP list entries and queued webhook payloads. Use disk encryption
and TLS in any real deployment.

### Audit trail

Each event carries an HMAC-SHA256 (keyed by `SECRET_KEY`) over its content and
the previous hash. Events are spread over 16 independent chains by entity, so
writes for different entities rarely wait on each other. Each chain has a keyed
head row with its event count and last hash, so edits, insertions and deletions,
including truncation, are detected. Verification reads a consistent snapshot and
does not block writers. Someone with database write access who also kept old head
rows could roll the log back, so export the heads externally if that matters.
Changing `SECRET_KEY` invalidates existing hashes.

The log stores no names, dates of birth or document numbers. It does contain IP
addresses and webhook URLs, so set a retention policy.

### Rate limiting

Fixed window rate limiting per client IP, stored in Redis. It fails open if Redis
is unavailable.

| Route              | Limit         |
| ------------------ | ------------- |
| `POST /kyc/submit` | 10 req / 60s  |
| `POST /kyc/upload` | 5 req / 60s   |
| `POST /aml/check`  | 100 req / 60s |
| All others         | 200 req / 60s |

Returns `HTTP 429` with a `Retry-After` header when exceeded. `/health`,
`/metrics` and the API docs are not limited.

---

## API Reference

Interactive documentation is at `http://localhost:8000/docs`. "Service" endpoints
also accept an administrator key.

### KYC

| Method  | Endpoint                  | Access  | Description                               |
| ------- | ------------------------- | ------- | ----------------------------------------- |
| `POST`  | `/kyc/submit`             | service | Submit a KYC application                  |
| `POST`  | `/kyc/upload/{user_id}`   | service | Upload the identity document and score it |
| `GET`   | `/kyc/status/{user_id}`   | service | Status and score                          |
| `GET`   | `/kyc/queue`              | admin   | All submissions (`status` filter)         |
| `GET`   | `/kyc/document/{user_id}` | admin   | Download the document (logged)            |
| `PATCH` | `/kyc/review/{user_id}`   | admin   | Decide an application that is in review   |

### AML

| Method  | Endpoint           | Access  | Description                                |
| ------- | ------------------ | ------- | ------------------------------------------ |
| `POST`  | `/aml/check`       | service | Check a transaction                        |
| `GET`   | `/aml/flags`       | admin   | Checks (`flagged_only`, `user_id` filters) |
| `GET`   | `/aml/flags/{id}`  | admin   | One check in detail                        |
| `PATCH` | `/aml/review/{id}` | admin   | Move a case (`status` query parameter)     |

### Audit

| Method | Endpoint                   | Access | Description                               |
| ------ | -------------------------- | ------ | ----------------------------------------- |
| `GET`  | `/audit/trail/{entity_id}` | admin  | History of one entity, oldest first       |
| `GET`  | `/audit/recent`            | admin  | Latest events across all entities         |
| `GET`  | `/audit/verify`            | admin  | Verify the hash chains (tamper detection) |

### Rules

| Method | Endpoint                   | Access  | Description                        |
| ------ | -------------------------- | ------- | ---------------------------------- |
| `GET`  | `/rules/`                  | service | Loaded jurisdiction codes          |
| `GET`  | `/rules/{code}`            | service | Full rule set                      |
| `POST` | `/rules/check/transaction` | service | Check an amount against the limits |
| `POST` | `/rules/check/age`         | service | Check the age gate                 |
| `POST` | `/rules/reload`            | admin   | Reload the YAML files              |

### Webhooks

| Method   | Endpoint                    | Access | Description          |
| -------- | --------------------------- | ------ | -------------------- |
| `POST`   | `/webhooks/`                | admin  | Register an endpoint |
| `GET`    | `/webhooks/`                | admin  | List webhooks        |
| `DELETE` | `/webhooks/{id}`            | admin  | Remove a webhook     |
| `GET`    | `/webhooks/{id}/deliveries` | admin  | Delivery history     |

### Admin and system

| Method   | Endpoint           | Access        | Description              |
| -------- | ------------------ | ------------- | ------------------------ |
| `GET`    | `/admin/stats`     | admin         | Dashboard summary counts |
| `GET`    | `/admin/sanctions` | admin         | Sanctions list status    |
| `GET`    | `/admin/pep/list`  | admin         | View the PEP list        |
| `POST`   | `/admin/pep`       | admin         | Add a PEP entry          |
| `DELETE` | `/admin/pep/{id}`  | admin         | Remove a PEP entry       |
| `GET`    | `/health`          | public        | Process liveness         |
| `GET`    | `/metrics`         | metrics token | Prometheus metrics       |

---

## KYC Pipeline

```
pending -> processing -> verified
                      -> rejected
                      -> review -> verified
                                -> rejected
```

### Identity score

The score runs from 0 to 1.

| Part                  | Weight |
| --------------------- | ------ |
| OCR confidence        | 40%    |
| Name match            | 35%    |
| Document number match | 25%    |

With `tesseract`, the declared name must equal the name the document gives as
the holder's: the value of a name label (name, full name, or surname plus given
names) or the name in a passport MRZ. Every part must be there, including middle
names, and a single word name is never enough. Anything else, including a
document with no name label, goes to review.

PEP screening at upload covers the declared name and the text read from the
document, and later AML checks include the names found on it. The review panel
says why an application was held (`name not confirmed`, `pep match`).

Hard rules take priority over the score:

- Applicants under the minimum age are always rejected.
- A name, number or date of birth mismatch, or a PEP match, is never verified
  automatically.
- Otherwise: 0.75 or more is `verified`, 0.50 to 0.74 is `review`, below is
  `rejected`.

### Document reading

`OCR_SERVICE_URL` selects the provider.

| Value            | Behaviour                                                         |
| ---------------- | ----------------------------------------------------------------- |
| `tesseract`      | Default. JPEG, PNG and the first page of a PDF, English only      |
| `mock`           | Echoes the application without reading anything. Development only |
| An `http(s)` URL | External service, called at `/ocr`                                |

`tesseract` retries corrected versions of the image (rotation, skew, lighting,
perspective) and reads the passport MRZ with its check digits. A page with too
little readable text returns 422 and can be uploaded again. An external service
receives `document_base64`, `media_type` and `document_type`, and returns the same
fields.

### Tamper signals

Any of these sends a submission to review instead of verifying it:

- a document number or file already used by another customer
- editing software left in the file
- an expired passport
- MRZ check digits, name or nationality that do not agree
- a passport whose MRZ cannot be read

These are not forgery detection. A well made fake raises none of them, and
nothing checks that the holder is the applicant. Accuracy has only been measured
on synthetic images. Use a specialist identity verification provider before
onboarding real customers: it can be plugged in through `OCR_SERVICE_URL` and
may return its own `fraud_signals`.

---

### Sanctions screening

The declared name, and any name read from the document, is compared with every
individual and alias on the list. The comparison ignores case, accents,
punctuation and word order, and tolerates small spelling differences. A single
shared first name or surname is not enough on its own.

| Outcome          | Meaning                               | Result                       |
| ---------------- | ------------------------------------- | ---------------------------- |
| `clear`          | Nothing found                         | Normal decision              |
| `possible_match` | Similar to a listed person            | Always goes to manual review |
| `unscreenable`   | The name is not in the Latin alphabet | Never verified automatically |
| `unavailable`    | The list cannot be used               | Never verified automatically |

Reviewers see the listed name, the programme, the listed dates of birth and why
it matched. Approving anything other than `clear` needs a note, and the applicant
is screened again with the current list first. Applicants and service keys are
never told about a match. The audit log records the outcome and list version,
without names or dates of birth.

This is screening at the time of verification only. It does not re-screen
verified customers when the list changes, screen companies or AML
counterparties, read other lists, transliterate other alphabets, or check
adverse media. Test the matching against your own risk appetite before relying
on it.

## AML Monitoring

The jurisdiction comes from the `X-Jurisdiction` header, the `jurisdiction`
query parameter or `DEFAULT_JURISDICTION`. Unknown codes are rejected.

| Rule                  | Trigger                                        | Score  | Always flags |
| --------------------- | ---------------------------------------------- | ------ | ------------ |
| Reporting threshold   | At or above the rule file's threshold          | 0.40   | yes          |
| Single limit          | Above `max_single_transaction`                 | 0.30   | yes          |
| Daily aggregate       | 24 hour total above `daily_aggregate_limit`    | 0.35   | yes          |
| Structuring           | 3 or more just under the threshold in 24 hours | 0.40   | yes          |
| Velocity              | More than 10 transactions in 60 minutes        | 0.35   | yes          |
| Blocked country       | In `blocked_countries` (status `blocked`)      | 1.00   | yes          |
| High risk country     | In `high_risk_countries`                       | scaled | yes          |
| Monitored country     | In `enhanced_monitoring`                       | 0.25   | no           |
| PEP match             | Name or alias match                            | 0.50   | yes          |
| Unsupported currency  | No conversion rate available                   | 0.40   | yes          |
| Customer not verified | No KYC record, pending or in review            | 0.40   | yes          |
| Customer rejected     | Failed KYC (status `blocked`)                  | 1.00   | yes          |

| Behaviour     | Detail                                                                                                                                |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| KYC required  | With `AML_REQUIRE_KYC=true` (default) a `user_id` is required, so the history rules and the customer's jurisdiction cannot be skipped |
| Scoring       | Rules that do not always flag add to the score; the total flags at `AML_HIGH_RISK_SCORE`                                              |
| PEP screening | Uses the KYC and document names of `user_id` plus `sender_name` and `counterparty_name`                                               |
| Not screened  | With no name the response has `pep_screened: false`. Treat that as not screened, not as clear                                         |
| Idempotency   | `transaction_id` is unique. An identical retry returns the original result; different data returns 409                                |

### Case statuses

| From           | Can move to                            |
| -------------- | -------------------------------------- |
| `flagged`      | `under_review`, `escalated`, `cleared` |
| `under_review` | `escalated`, `cleared`                 |
| `escalated`    | `under_review`, `cleared`              |
| `blocked`      | `escalated`                            |

### Exchange rates

Thresholds are compared in the jurisdiction's currency. By default the rates are
a fixed, indicative table. Set `FX_RATES_URL` (for example
`https://open.er-api.com/v6/latest/USD`, which
[requires attribution](https://www.exchangerate-api.com)) for daily rates. If the
feed is older than `FX_MAX_AGE_HOURS`, foreign currency transactions are flagged
for review. Production mode requires a feed.

---

## Jurisdiction Rules

| Code | Jurisdiction         |
| ---- | -------------------- |
| `US` | United States        |
| `GB` | United Kingdom       |
| `EU` | European Union       |
| `SG` | Singapore            |
| `AE` | United Arab Emirates |

To add your own, create `rules/jurisdictions/XX.yaml`, including `currency`.
Changed files are picked up automatically by every worker, with no restart.

```yaml
# rules/jurisdictions/MY.yaml
jurisdiction: MY
currency: MYR
effective_date: "2024-01-01"
authority: "BNM (Bank Negara Malaysia)"

transaction_limits:
  max_single_transaction: 200000 # MYR
  cash_reporting_threshold: 50000 # MYR

age_gate:
  minimum_age: 18

kyc_tiers:
  - level: basic
    threshold: 0
    requirements: [name_verification, ic_or_passport]
  - level: enhanced
    threshold: 50000
    requirements: [name_verification, ic_or_passport, source_of_funds]

required_disclosures:
  - "Regulated by Bank Negara Malaysia under AMLATFPUAA 2001."

aml_rules:
  sar_threshold: 25000
  structuring_detection: true

geographic_restrictions:
  blocked_countries: [KP, IR]
```

The built in rate table has no MYR, so this example needs `FX_RATES_URL`.
Without it, transactions in other currencies are flagged for manual review.

The bundled values are illustrative. Have them checked by a compliance specialist
before relying on them.

### Rule sources and sign-off

Country lists in `rules/lists/` (FATF, EU) are merged into the jurisdictions that
name them, and only ever add countries. They must be updated when the publishers
change them.

`rules/COMPLIANCE_REVIEW.md` records what was checked, what is internal policy and
what is still open. It is not a compliance sign-off. With `ENVIRONMENT=production` (or
`RULES_REQUIRE_APPROVAL=true`) a rule set is used only after a reviewer approves
that exact content:

```bash
docker compose run --rm --user root api \
  python -m src.tools.approve_rules US --reviewer "Full Name"
```

---

## Webhooks

| Event           | Sent when                           |
| --------------- | ----------------------------------- |
| `kyc.submitted` | An application is submitted         |
| `kyc.verified`  | An application is verified          |
| `kyc.rejected`  | An application is rejected          |
| `kyc.review`    | An application needs manual review  |
| `aml.flagged`   | A transaction is flagged or blocked |
| `aml.cleared`   | An administrator clears a case      |
| `*`             | Subscribes to all of the above      |

Each delivery includes `X-Clarium-Signature: sha256=<hmac>` when a secret is set.
Verify it on your server:

```python
import hmac, hashlib, json

def verify(secret: str, payload: dict, signature: str) -> bool:
    body = json.dumps(payload, sort_keys=True).encode()
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", signature)
```

**Verify against the raw request body** where your framework allows it.

| Topic        | Behaviour                                                                                                  |
| ------------ | ---------------------------------------------------------------------------------------------------------- |
| Retry policy | Up to 3 attempts in total, waiting 30s and then 60s, then marked `failed`                                  |
| Targets      | Private and reserved addresses are refused. List trusted internal hosts in `WEBHOOK_ALLOWED_PRIVATE_HOSTS` |
| Egress       | DNS answers can change after validation, so restrict egress at the network level too                       |

---

## Admin Dashboard

React single page app at `http://localhost:3000` with six pages.

| Page          | Features                                                                |
| ------------- | ----------------------------------------------------------------------- |
| **Dashboard** | KYC counts by status (chart), AML totals, PEP matches, audit event rate |
| **KYC Queue** | Filterable table, review panel, document download, verify or reject     |
| **AML Flags** | Risk score, flag reasons, PEP badge, one click case updates             |
| **Audit Log** | Search by entity ID, recent events, integrity verification button       |
| **Webhooks**  | Register and delete endpoints, choose events, set an HMAC secret        |
| **Rules**     | Browse transaction limits, KYC tiers and disclosures, hot reload        |

---

## Monitoring

```bash
# set ALERT_WEBHOOK_URL in .env first, then
./scripts/init_env.sh
docker compose --profile monitoring up -d
```

| Service      | URL                   |
| ------------ | --------------------- |
| Prometheus   | http://localhost:9090 |
| Alertmanager | http://localhost:9093 |

The API serves `/metrics` to holders of `METRICS_TOKEN`; the public proxy does
not expose it. The worker publishes audit verification, review backlog, webhook
and rule approval gauges.

| Alert group  | Alerts in `monitoring/alerts.yml`                                                                                            |
| ------------ | ---------------------------------------------------------------------------------------------------------------------------- |
| Availability | Unreachable service, server errors, latency                                                                                  |
| Integrity    | Failed or stale audit verification                                                                                           |
| Operations   | Rejected key spikes, Redis and OCR failures, tamper signals, abandoned webhooks, review backlog, rate feed, unapproved rules |

Alertmanager posts its standard webhook JSON, so Slack, email or paging need
their own receiver in `monitoring/alertmanager.yml`.

---

## Development

### Project structure

| Path                      | Contents                                            |
| ------------------------- | --------------------------------------------------- |
| `backend/src/routers/`    | HTTP endpoints                                      |
| `backend/src/services/`   | KYC, OCR, AML, screening, audit, rules and webhooks |
| `backend/src/security/`   | API keys, encryption and webhook URL checks         |
| `backend/src/middleware/` | Rate limiting and request metrics                   |
| `backend/src/models/`     | ORM models                                          |
| `backend/src/schemas/`    | Request and response validation                     |
| `backend/src/workers/`    | Webhook delivery and monitoring                     |
| `backend/src/tools/`      | Key rotation and rule approval                      |
| `backend/tests/`          | Backend test suite and OCR fixtures                 |
| `frontend/`               | React admin dashboard                               |
| `infra/postgres/`         | Schema and migrations                               |
| `rules/`                  | Jurisdiction files, published lists and approvals   |
| `monitoring/`             | Prometheus, alert rules and Alertmanager            |
| `scripts/`                | Secrets, API keys, smoke and migration tests        |

### Testing

```bash
make test                      # backend
(cd frontend && npm test)      # dashboard
./scripts/smoke_test.sh        # against a running Docker stack
```

The OCR tests need `tesseract` and `poppler-utils` and are skipped without them.

To run against PostgreSQL with the `init.sql` schema (the database is wiped):

```bash
cd backend
TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/clarium_test pytest
```

| Suite     | Covers                                              | Needs                |
| --------- | --------------------------------------------------- | -------------------- |
| Backend   | API, rules, audit, OCR and hardening, on SQLite     | Python 3.11          |
| Backend   | The same on the real schema, plus concurrency tests | PostgreSQL           |
| Migration | Upgrade from 0.1 (`scripts/test_migration.sh`)      | `psql`, `PG*` set    |
| Frontend  | Dashboard tests                                     | Node 24              |
| Smoke     | End to end through nginx, including OCR             | Running Docker stack |

---

## CI/CD

`.github/workflows/cicd.yml` runs on pushes and pull requests to `main` and
`develop`, on `v*` tags, on demand and every Monday.

| Job               | What it does                                                       |
| ----------------- | ------------------------------------------------------------------ |
| lint              | Formatting, shell, Dockerfiles, workflows and alert rule tests     |
| backend           | Tests on SQLite and PostgreSQL, 85% coverage gate, migration test  |
| frontend          | Dashboard tests and build                                          |
| dependency-audit  | pip-audit and npm audit                                            |
| dependency-review | Blocks pull requests that add vulnerable dependencies              |
| secret-scan       | gitleaks over the full history                                     |
| codeql            | CodeQL for Python, JavaScript and workflows                        |
| images            | Builds both images and blocks on fixable high or critical findings |
| smoke-test        | Starts the stack with monitoring and runs `scripts/smoke_test.sh`  |
| ci-success        | Single status to require in branch protection                      |

The Monday run performs the dependency audit, secret scan and CodeQL only.

In the repository settings, enable the dependency graph, require the
**CI success** check before merging into `main` and turn off CodeQL "default
setup" so it does not conflict.

---

## Integrating With Other Services

**From Flowlet:**

```python
import os

import httpx

CLARIUM_URL = "http://clarium-api:8000"
API_KEY = os.environ["CLARIUM_SERVICE_KEY"]

# KYC check before onboarding
async def verify_user(user_id: str, doc_data: dict) -> dict:
    async with httpx.AsyncClient(headers={"X-API-Key": API_KEY}) as c:
        await c.post(f"{CLARIUM_URL}/kyc/submit", json={**doc_data, "user_id": user_id})
        r = await c.get(f"{CLARIUM_URL}/kyc/status/{user_id}")
        return r.json()

# AML check before processing payment
async def screen_transaction(txn: dict) -> bool:
    async with httpx.AsyncClient(headers={"X-API-Key": API_KEY}) as c:
        r = await c.post(f"{CLARIUM_URL}/aml/check", json=txn)
        result = r.json()
        r.raise_for_status()
        # "not screened" is not the same as "clear"
        return not result["flagged"] and result["pep_screened"]
```

A new application stays `pending` until its document is uploaded to
`/kyc/upload/{user_id}`.

**Register webhook for real-time KYC notifications:**

```bash
export ADMIN_KEY=$(grep '^ADMIN_API_KEYS=' .env | cut -d: -f2)

curl -X POST http://localhost:8000/webhooks/ \
  -H "X-API-Key: $ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "http://flowlet-api:8001/hooks/kyc",
    "secret": "shared-hmac-secret",
    "events": ["kyc.verified", "kyc.rejected"]
  }'
```

An internal host such as `flowlet-api` must be listed in
`WEBHOOK_ALLOWED_PRIVATE_HOSTS`, and share a Docker network with Clarium.

---

## License

MIT. See [LICENSE](LICENSE).
