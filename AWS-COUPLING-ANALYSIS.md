# AWS Coupling Analysis and Infrastructure-as-Code Options

**Status:** proposal, open for discussion · **Last revised:** 2026-12-14

## Summary

- **The business logic is already AWS-free.** File validation, the document-type policy, the data models and the
  S3 key layout don't import boto3. They are the parts that would move unchanged to another platform.
- **The real AWS coupling is in the architecture, not the API calls.** Step Functions task tokens, pinned S3 object
  versions, pre-signed POST policies, tag-based bucket policies and the API Gateway authorizer are what a move
  would actually have to replace. Wrapping each boto3 call in an interface would not replace any of them.
- **We recommend against building multi-cloud abstractions now.** No migration is planned, and interfaces designed
  around a single implementation usually need rework once a second one exists. Spend the effort on dependency
  injection and tests instead; they pay off on AWS today.
- **Terraform is a separate decision from portability.** A Terraform version of this stack still creates AWS
  resources. Switch only for team or tooling reasons (listed below). Expect 2–3 weeks, most of the risk being in
  the Step Functions definition and the IAM policies.

## 1. Where the coupling is

### Code that calls AWS directly

| Module | AWS dependency | Cost to replace |
|---|---|---|
| [repository.py](src/docsvc_common/repository.py) | DynamoDB conditional updates and transactions implement the document state machine and idempotency keys | Medium. Needs a store with conditional writes (e.g. PostgreSQL row locks). |
| [dispatcher.py](src/pipeline/dispatcher.py), [steps.py](src/pipeline/steps.py), [validator.py](src/pipeline/validator.py) | Lambda handler shapes, Step Functions execution names used for deduplication | High. See the workflow row below. |
| [scanner/worker.py](src/scanner/worker.py) | SQS receive and visibility extension, Step Functions task-token success, failure and heartbeat calls | High. The task-token protocol *is* the scanner's link to the workflow. |
| [control_api/handler.py](src/control_api/handler.py) | `generate_presigned_post` for uploads, `generate_presigned_url` for downloads, Powertools API Gateway resolver | Medium |
| [upload_service/main.py](src/upload_service/main.py) | `upload_fileobj` to the quarantine bucket | Low |
| [upload_service/jwt_auth.py](src/upload_service/jwt_auth.py) | Cognito issuer URL format | Low. It is a generic OIDC JWT check; the issuer URL and JWKS endpoint are its only Cognito specifics. |
| [policy.py](src/docsvc_common/policy.py) | AppConfig polling | Low. Already behind the `PolicySource` interface, with a static-file implementation and an env-based factory. |

### Design decisions that depend on AWS behaviour

These live mostly in [infra/](infra/) and are the bulk of any migration:

| Decision | Where | What a replacement must provide |
|---|---|---|
| Workflow defined as a Step Functions state machine, with the scanner reporting back through task tokens | [infra/pipeline.py](infra/pipeline.py), worker | A durable workflow engine with retries, catches, timeouts and external task completion |
| Each step processes a pinned S3 object version, so a re-upload can't swap content mid-pipeline | dispatcher, steps, worker | Versioned object storage, or content-addressed copies |
| Pre-signed POST policy fixes the key, content type and exact byte size | control API | Signed upload URLs with size and content-type conditions |
| Bucket policies: only named roles may write; documents are readable only when tagged `scan-status=CLEAN` | [infra/storage.py](infra/storage.py) | Equivalent storage-level guardrails, independent of application IAM |
| Control API auth and scope checks done by the API Gateway Cognito authorizer, not in code | [infra/control_api.py](infra/control_api.py) | Auth middleware in the API itself |
| S3 → EventBridge → SQS fan-in that starts the workflow | [infra/pipeline.py](infra/pipeline.py) | Object-created events from the storage layer |

### Already portable

[validation.py](src/docsvc_common/validation.py), [deep_validation.py](src/pipeline/deep_validation.py),
[models.py](src/docsvc_common/models.py), the policy models in [policy.py](src/docsvc_common/policy.py),
[keys.py](src/docsvc_common/keys.py) (string formatting only) and [util.py](src/docsvc_common/util.py).

## 2. Recommendations

### Do now: improves the code on AWS, and any later move

1. **Inject dependencies instead of creating clients at import time.** Every handler builds its repository, S3
   client and policy source as module globals, which is why the handlers have no unit tests. Pass them in, or
   build them in one small factory per entry point. No multi-backend container needed.
2. **Test the untested entry points with `moto`.** Today the suite covers validation, deep validation, the clamd
   protocol and the repository. Missing: the dispatcher, the pipeline steps (mark, promote, finalize), the scanner
   worker and the Upload Service. `moto` already runs the repository tests without AWS credentials.
3. **Keep the domain modules free of boto3.** Add a review rule or an import-linter check, so the portable core
   stays portable.

### Defer until a migration is actually planned

- Interfaces for the document store, object store, workflow engine and token verifier, and the alternative
  implementations (PostgreSQL, GCS, MinIO, Temporal, Keycloak). Designed today, they would mirror the AWS API they
  wrap and leave the design decisions in section 1 unsolved.
- A YAML backend configuration layer and feature flags for gradual backend switching.

## 3. Terraform

### What switching would and wouldn't do

A Terraform version of this stack still uses `aws_*` resources, so it **does not** reduce AWS coupling. Good
reasons to switch:

- The organization standardizes on Terraform, or the team knows it better than CDK.
- One tool should also manage non-AWS providers (DNS, monitoring, GitHub, and so on).
- The team prefers `terraform plan` diffs and explicit state over CloudFormation stacks and their rollback
  behaviour.

If Terraform's BSL license is a concern, OpenTofu is a drop-in alternative. CDK for Terraform is not an option:
HashiCorp has deprecated it.

If none of these reasons apply, staying on CDK is the cheaper choice.

### Effort

The CDK code is about 620 lines of Python; the Terraform equivalent is likely 1,500–2,500 lines, because CDK
generates much of it today:

| CDK today | Terraform equivalent | Effort |
|---|---|---|
| Docker image assets for the Lambdas, Upload Service, scanner and clamd sidecar, built and pushed on deploy | A CI job builds and pushes images to Terraform-managed ECR repositories; deploys reference image digests | Medium. Digest pinning is an improvement in itself. |
| Step Functions graph written in Python (~25 states with retries and catches) | Hand-written Amazon States Language JSON via `templatefile()` | **Highest.** Easy to get subtly wrong. |
| `grant_*` calls (S3, KMS, DynamoDB, AppConfig, task-token responses) | Explicit IAM policy documents, including the KMS permissions S3 multipart uploads need | High |
| `ApplicationLoadBalancedFargateService`, `QueueProcessingFargateService` | `terraform-aws-modules/ecs` and `alb`, or raw resources; queue-depth step scaling and the clamd health-check dependency built by hand | Medium–high |
| VPC with 2 AZs, one NAT gateway, S3 and DynamoDB gateway endpoints | `terraform-aws-modules/vpc` | Low |
| Storage, Cognito, AppConfig, SQS, CloudWatch alarms, API Gateway | Direct resource mapping | Low–medium |
| `app.py` validates the document-type policy at synth time | A CI check before `terraform apply` | Low |

Total: roughly 2–3 weeks including CI and a rehearsed production import.

### Proposed layout

```
terraform/
  modules/
    network/  storage/  auth/  policy_config/  ecr/
    pipeline/        # Lambdas, queues, alarms, states.asl.json.tftpl
    scanner/  control_api/  upload_service/
  envs/
    dev/  prod/      # S3 remote state (use_lockfile), per-environment tfvars
```

Production marks the buckets, documents table, KMS key and user pool `prevent_destroy`. Dev environments use
`force_destroy`, matching the CDK stack's new `ephemeral` flag.

### Migration plan

1. **Images.** Build all images in CI and push them to ECR repositories created by Terraform.
2. **Parallel dev environment.** Port the modules and deploy a fresh dev environment next to the CDK stack. Verify
   it with `pytest`, the web test console and its sample files (a valid PDF is stored; a PDF with JavaScript, a
   text file named `.pdf` and a double extension are rejected).
3. **Production cutover.** Bring the stateful resources into Terraform with `import` blocks: the three buckets,
   the documents table, the KMS key, and the Cognito user pool with its app clients, which keeps users and client
   secrets. Create everything else fresh, then delete the CDK stack; its stateful resources are already set to
   `RETAIN`, so the stack deletion leaves them in place. **The Control API and Upload Service URLs change**: clients
   need the new URLs, or put a custom domain in front of both before the cutover.
4. **Cleanup.** Remove `infra/`, `app.py`, `cdk.json` and the CDK dependency group.

## 4. Decision needed

1. Approve the "do now" items in section 2.
2. Decide whether any of the Terraform reasons in section 3 apply. If yes, start with migration steps 1 and 2,
   which carry no production risk.

## Appendix: corrections to the previous version of this document

| Previous claim | Correction |
|---|---|
| `upload_service/main.py` calls `generate_presigned_post` | The pre-signed POST is in `control_api/handler.py`; the Upload Service uses `upload_fileobj`. |
| `quarantine_key(tenant_id, …)` returns `quarantine/{tenant}/{id}` | The layout is `incoming/{owner}/{documentId}`, keyed by owner, not tenant. |
| "Only repository is tested" | Validation, deep validation, the clamd protocol and the repository are tested. |
| Repository tests need real AWS | They use `moto` and need no credentials. |
| The S3 key layout couples AWS to validation | `keys.py` only formats strings and has no link to validation. |
| AppConfig needs a configuration interface | `PolicySource` already is one. The proposed `ConfigProvider` would also have dropped its safety behaviour: keep the last good policy when a new one is invalid, refuse requests when none was ever loaded. |
| `models.py` coupling | Previously listed as both medium and low coupling; it is AWS-free. |
| "Swapping backends is an environment variable + config change"; ~40% rewrite; 1–2 day estimates | Not supported: the design decisions in section 1 would remain. |
