# Document Service (docsvc)

A secure document-ingestion service on AWS. Clients upload files (PDF, Office documents, images); each file is
validated against a configurable type policy and scanned for malware with ClamAV. Only clean files reach
permanent storage, and clients can then download them. Everything — infrastructure and runtime code — is
Python, deployed with AWS CDK.

## How it works

```
                 ┌──────────────── Managed channel (external partners) ───────────────┐
 client ──JWT──► Upload Service (FastAPI on Fargate, behind an ALB)  POST /v1/documents ─┐
                                                                                        │ writes to
                 ┌──────────────── Pre-signed channel (internal clients) ─────────────┐  ▼
 client ──JWT──► Control API (API Gateway + Lambda)  POST /v1/uploads ──► S3 POST URL ─► Quarantine bucket
                                                                                        │ incoming/{owner}/{docId}
                                                                    S3 "Object Created" │ (EventBridge → SQS)
                                                                                        ▼
                                                    Dispatcher Lambda ──► Step Functions (one run per document)
                                                                                        │
          MarkUploaded ─► ValidateType ─► MalwareScan (SQS + task token) ─► Promote ─► Documents bucket
                │               │                 │                                    users/{owner}/{yyyy}/{MM}/{dd}/{docId}.{ext}
                └───────────────┴─────────────────┴──► Finalize (REJECTED / INFECTED / SCAN_FAILED / FAILED)
                                                          infected files → Forensics bucket + SNS alert
```

### Two upload channels

| Channel | Endpoint | For | Scope |
|---|---|---|---|
| **Managed** | Upload Service `POST /v1/documents` (multipart, field `files`) | External partners, simple clients | `docs/write` |
| **Pre-signed** | Control API `POST /v1/uploads`, then a direct S3 POST per file | Internal / first-party clients, large files | `docs/presign` |

The managed channel streams files through the service into quarantine. By default it waits up to
`SYNC_WAIT_SECONDS` (25 s) for the pipeline and answers `201` (all stored), `207` (mixed), `422` (all
rejected) or `202` (still processing). Send `Prefer: respond-async` to get `202` right away.

The pre-signed channel returns one S3 POST policy per accepted file. Each policy fixes the key, content type
and **exact** byte size. [clients/docsvc_client.py](clients/docsvc_client.py) wraps the whole flow (initiate → upload → wait) in a
single `upload()` call.

Both channels accept an `Idempotency-Key` header. A repeated request replays the stored response.

### Control API (read side)

All routes are under `/v1` and require a Cognito access token. Callers see only their own documents; another
owner's IDs return `404`.

| Method & path | Scope | Purpose |
|---|---|---|
| `POST /uploads` | `docs/presign` | Start pre-signed uploads |
| `GET /documents/{id}` | `docs/read` | Document status and metadata |
| `GET /documents/{id}/content` | `docs/read` | `302` to a 5-minute pre-signed download (only when `STORED`) |
| `GET /batches/{id}` | `docs/read` | Status of every document in a request |
| `GET /document-types` | `docs/read` | Accepted types and limits for the caller's tenant |

### Document lifecycle

`PENDING_UPLOAD → UPLOADED → VALIDATING → SCANNING → STORED`

Terminal failure states are `REJECTED`, `INFECTED`, `SCAN_FAILED` and `FAILED`. Every change is a conditional
DynamoDB update ([repository.py](src/docsvc_common/repository.py)), so retries and duplicate events are safe. A document that is never
uploaded expires through the table's TTL after 24 h.

### Layered validation

| Layer | What | Where |
|---|---|---|
| L1 | File name sanitization, extension allow-list, double-extension and bidi tricks, declared MIME type, size | [validation.py](src/docsvc_common/validation.py) — runs before any upload is accepted |
| L2 | S3 POST policy pins content type and exact size | [control_api/handler.py](src/control_api/handler.py) |
| L3 | Magic-byte signature must match the declared type | Inline in the Upload Service, and again in the pipeline |
| L4 | Structural checks: PDF JavaScript/actions/encryption/embedded files; OOXML macros, zip bombs, unsafe paths, required parts | [deep_validation.py](src/pipeline/deep_validation.py) |
| Scan | ClamAV `INSTREAM` scan of the pinned S3 object version | [scanner/worker.py](src/scanner/worker.py) + clamd sidecar |

The pipeline fails closed. `SCAN_FAILED` and `FAILED` objects are never promoted; they stay in quarantine until
the 7-day lifecycle rule removes them. S3 bucket policies add a second guard: only listed roles can write to
each bucket, and objects in the documents bucket can be read only if tagged `scan-status=CLEAN`.

### Document-type policy

[config/document-types.json](config/document-types.json) defines the accepted types: extensions, MIME types, magic bytes, size limits,
deep-validator rules and per-tenant allow-lists (`tenantOverrides`). It is deployed as an **AWS AppConfig**
hosted configuration. The services poll it every ~45 s, so you can change it without redeploying code. If a new
version is invalid, the services keep using the last good version. If no valid version was ever loaded, they
refuse requests (`503`). `app.py` validates the file when the stack is synthesized, so an invalid policy fails
the deploy.

Set `POLICY_FILE=/path/to/document-types.json` to load the policy from a local file instead of AppConfig (useful in
local development).

## Repository layout

```
pyproject.toml             Python dependencies, one group per image (uv), pytest settings
uv.lock                    Locked versions of every dependency
scripts/lock.py            Re-locks and exports src/requirements/*.txt for the Docker images
app.py                     CDK entry point (validates the policy, builds the stack)
cdk.json                   CDK app command + context defaults
config/document-types.json Accepted document types (deployed via AppConfig)
infra/                     CDK constructs
  stack.py                   VPC, ECS cluster, wiring, stack outputs
  storage.py                 KMS key, S3 buckets (quarantine/documents/forensics), DynamoDB tables, SNS, bucket guardrails
  auth.py                    Cognito user pool, `docs/*` scopes, internal/partner/web app clients
  policy_config.py           AppConfig application/profile/deployment
  control_api.py             API Gateway REST API + Lambda
  upload_service.py          Fargate service behind an ALB, autoscaling
  pipeline.py                Step Functions state machine, dispatcher, SQS queues, alarms
  scanner.py                 ClamAV Fargate fleet scaled on scan-queue depth
src/
  docsvc_common/           Shared library: models, repository, policy, validation, keys, auth, settings
  control_api/             Lambda handler (Powertools REST resolver)
  pipeline/                Lambdas: dispatcher, steps (mark/promote/finalize), validator, deep_validation
  upload_service/          FastAPI app, Cognito JWT verifier, body-size limit middleware
  scanner/                 SQS worker + clamd client; clamav/ holds the clamd sidecar image
  Dockerfile.lambda        One image for all Lambdas (handler chosen per function)
  requirements/            Per-image pinned requirements, generated from uv.lock (do not edit)
clients/docsvc_client.py   Python SDK for the pre-signed channel
web/                       React test console for trying the deployed backend in a browser
tests/                     Unit tests (validation, deep validation, clamd protocol, repository)
AWS-COUPLING-ANALYSIS.md   Where the AWS coupling is, what to do about it, and a Terraform option
```

## Prerequisites

- [uv](https://docs.astral.sh/uv/), which also installs Python 3.12 if you don't have it
- Docker (CDK builds the Lambda and container images, `linux/amd64`)
- Node.js + AWS CDK CLI (`npm install -g aws-cdk`), with the target account/region bootstrapped (`cdk bootstrap`)
- AWS credentials for the target account

## Development

```bash
uv sync          # creates .venv with every dependency group, at the versions in uv.lock
uv run pytest
```

pytest's settings in `pyproject.toml` put both `src/` and the repository root on the import path. The repository
tests use `moto` to mock DynamoDB, so no AWS account is needed to run the suite.

### Changing dependencies

Dependencies live in `[dependency-groups]` in `pyproject.toml`, one group per Docker image (`lambda`,
`upload`, `scanner`) plus `cdk` and `dev`. After editing them, or to upgrade a package
(`uv lock --upgrade-package pypdf`), run:

```bash
uv run scripts/lock.py
```

It updates `uv.lock` and regenerates `src/requirements/<image>.txt`. The Dockerfiles install those files with
`pip --require-hashes`, so the images get exactly the locked versions without needing uv. Commit all of them
together. In CI, `uv run scripts/lock.py --check` fails if any of them is out of date.

## Deployment

```bash
cdk deploy \
  -c cognitoDomainPrefix=<globally-unique-prefix> \
  -c certificateArn=arn:aws:acm:<region>:<account>:certificate/<id>
```

| Context key | Required | Meaning |
|---|---|---|
| `cognitoDomainPrefix` | yes | Cognito hosted-domain prefix; must be globally unique (the `CHANGE-ME` default is rejected) |
| `certificateArn` | yes, unless below | ACM certificate for the Upload Service ALB (HTTPS) |
| `allowInsecureHttp` | dev only | `true` to deploy the ALB on plain HTTP without a certificate |
| `ephemeral` | dev only | `true` makes `cdk destroy` delete everything, data included (see [Tearing down](#tearing-down)) |
| `corsOrigins` | no | Browser origins allowed by the API and the quarantine bucket (default `http://localhost:3000`) |
| `webCallbackUrls` | no | OAuth callback URLs for the web (SPA) client |

`cdk.json` runs the app with `uv run python app.py`, so the CDK CLI always uses the project's locked
environment.

Stack outputs include `ControlApiUrl`, `UploadServiceUrl`, `TokenUrl`, `UserPoolId` and the three client IDs.
Get the app-client secrets from the Cognito console.

### Tearing down

`cdk destroy` needs the same `-c` values you deployed with: the stack definition is rebuilt first, and it
refuses to build without `cognitoDomainPrefix` and `certificateArn` (or `allowInsecureHttp=true`).

How much it removes depends on how the stack was deployed:

- **Default:** the S3 buckets, the documents table, the KMS key, the Cognito user pool and the log groups are
  kept, so `cdk destroy` can't wipe production data. Delete them yourself if you no longer need them.
- **Deployed with `-c ephemeral=true`:** `cdk destroy` deletes everything, including every object version in
  the buckets, the tables and the user pool. The KMS key is scheduled for deletion after 7 days, the shortest
  period AWS allows. Use this for dev and test stacks only.

```bash
cdk deploy  -c ephemeral=true -c allowInsecureHttp=true -c cognitoDomainPrefix=<prefix>
cdk destroy -c ephemeral=true -c allowInsecureHttp=true -c cognitoDomainPrefix=<prefix>
```

Switching an existing stack from default to ephemeral takes a redeploy with the flag before `cdk destroy`.
Either way, the Docker images stay in the CDK bootstrap ECR repository, which other CDK apps share.

### Getting a token and uploading

```python
from clients.docsvc_client import ClientCredentials, DocumentServiceClient

token = ClientCredentials(TOKEN_URL, INTERNAL_CLIENT_ID, INTERNAL_CLIENT_SECRET)
docs = DocumentServiceClient(CONTROL_API_URL, token)
for result in docs.upload(["invoice.pdf", "scan.png"], client_reference="order-42"):
    print(result["fileName"], result["status"])
```

Managed channel with curl:

```bash
curl -H "Authorization: Bearer $TOKEN" -F files=@invoice.pdf -F files=@scan.png \
     -F clientReference=order-42 "$UPLOAD_SERVICE_URL/v1/documents"
```

## Test console (web/)

A React app for exercising a deployed stack from the browser. It signs you in through Cognito, uploads
through either channel, polls batches, downloads stored documents, and logs every request with its full
response. It also has one-click sample files that trigger specific outcomes: a valid PDF, a PDF with
JavaScript, a text file named `.pdf`, a double extension, and an unsupported type.

It needs Node.js 20.19 or later and a deployed stack:

```bash
cd web
npm install
npm run env:from-stack   # writes web/.env.local from the DocumentService stack outputs (uses the AWS CLI)
npm run dev              # http://localhost:3000
```

To fill in `web/.env.local` by hand instead, copy [web/.env.example](web/.env.example).

Cognito self sign-up is turned off, so create a user first:

```bash
aws cognito-idp admin-create-user --user-pool-id <UserPoolId> --username you@example.com \
  --user-attributes Name=email,Value=you@example.com Name=email_verified,Value=true
```

Cognito emails a temporary password, and the hosted sign-in page asks for a new one the first time you sign
in. You can also paste any access token, for example a client-credentials token for the partner client.
That's how you check what happens without the `docs/presign` scope.

How it reaches the backend:

- **Ports and URLs:** it must run on `http://localhost:3000`. That address matches the stack's default
  `corsOrigins` and the Cognito callback URL in `cdk.json`.
- **Dev-server proxy:** the Vite dev server forwards `/api/*` to the Control API and `/upload-service/*` to the
  Upload Service. The backend needs no CORS changes for that (the Upload Service has no CORS support).
- **Downloads:** the proxy follows the download redirect to S3 itself, so the documents bucket needs no CORS
  either.
- **Direct-to-S3 uploads:** pre-signed uploads go straight from the browser to the quarantine bucket, which
  already allows `localhost:3000`.
- **Sign-out:** it clears only the app's own tokens. The Cognito hosted-UI session stays, so the next sign-in
  may skip the password prompt.

This is a development tool, not a production frontend. Tokens live in `sessionStorage`, and the proxy only
exists in `npm run dev` and `npm run preview`.

## Operations

- **Alarms** (published to the `SecurityAlerts` SNS topic): failed workflow runs, messages in the ingest or
  scan dead-letter queue, and scan backlog older than 5 minutes. Malware detections are also published there.
- **Scanner**: each Fargate task runs a Python worker plus a clamd sidecar. Signatures are baked into the
  image and refreshed by `freshclam` at start-up and every 2 hours. One task always stays warm. The fleet
  scales out to 10 tasks based on scan-queue depth.
- **Limits** to keep in sync: clamd `StreamMaxLength` (1100 MB) and the scanner's `MAX_SCAN_BYTES` must be at
  least the largest `maxSizeMb` in the policy (1024 MB, for PDF).
- **Retention**: quarantine objects 7 days, forensics 180 days. Documents move to Intelligent-Tiering after
  30 days. Unless the stack is ephemeral, the buckets, the KMS key, the user pool and the documents table
  survive `cdk destroy` (see [Tearing down](#tearing-down)).

## License

Released under the [MIT License](LICENSE).
