# AWS Production Deployment Manual: Claim Reconciliation (FastAPI + Streamlit on ECS Fargate)

## Context

Phases 1-7 are complete: a LangGraph multi-agent app (reconcile, investigate, human review, report) with a Streamlit UI, running on your PC against local PostgreSQL. The live run matched 43 of 43 exceptions. It has no API, no container and no login.

**Goal:** add a FastAPI layer, then you deploy by hand in the AWS web console, learning why each service is there. You remove everything afterwards (Part E).

**Your decisions:** ECS Fargate; your own domain; production-grade but one Availability Zone (AZ); Claude writes the code (Part B), you do all AWS work (Parts C-E).

**On approval, Claude only saves this manual** as `.claude/plans/aws_deployment_manual.md`. Part B starts when you ask for it. Nothing is created in AWS by Claude.

| Part | Content | Who |
|---|---|---|
| A | Architecture and the reasons behind it | Read first |
| B | FastAPI, Docker and app changes | Claude |
| C | Deployment, steps 1-17 | You |
| D | Test, failure drills, interview answers | You |
| E | Removal | You |

---

# Part A. Architecture

```
Browser --HTTPS--> Route 53 (DNS) --> ALB + ACM certificate + WAF
                                       |  Cognito login (+ MFA)
 ------------------------------ VPC 10.0.0.0/16 -------------------------------
 Public subnets (a, b):   ALB (a+b), NAT gateway (a)
 Private app subnet (a):  ECS service UI  (Streamlit :8501)
                              | Service Connect  http://api:8000 + X-API-Key
                          ECS service API (FastAPI :8000, LangGraph agents)
                              |            |               |
 Private data subnets:    RDS PostgreSQL   EFS /app/outputs  NAT --> Anthropic API
 ------------------------------------------------------------------------------
 Supporting: ECR, Secrets Manager, IAM, CloudWatch, SNS, GitHub Actions (OIDC)
```

**"One AZ" still needs subnets in two.** An ALB requires two AZs, and an RDS subnet group must cover two. The second AZ holds only empty subnets and an ALB node. Tasks, database, EFS and NAT all run in AZ `a`. If `a` fails, the app is down: that is the trade-off you accepted.

### Why each service

| Service | Why we need it | Why not the alternative |
|---|---|---|
| ECS Fargate | Runs containers with no servers to patch | **Lambda:** 15-minute limit and no background threads after a response. **EC2:** you patch it. **EKS:** control-plane cost and complexity for two containers |
| ALB | HTTPS, Cognito login, health checks, WebSockets (Streamlit needs them) | **NLB** works at TCP level, so no login or host rules. **API Gateway** does not suit Streamlit's WebSocket traffic |
| RDS PostgreSQL | Managed backups, patching, encryption. Holds claims, run tables and LangGraph checkpoints | **PostgreSQL in a container:** you own backups and failover |
| EFS | The app writes a CSV, then reads and rewrites it after human review, perhaps days later. Fargate's own disk is lost when a task stops | **S3** is cheaper and more common for reports, but is not a file system, so graph code would change. Good next improvement |
| NAT gateway | Private tasks call Anthropic outbound; nobody can call in | **Public IPs on tasks** expose them |
| Secrets Manager | Passwords and keys injected at start, encrypted, audited | **`.env` in the image:** anyone with the image has your keys |
| Cognito | Login and MFA without writing password code | **Own login:** risky to build |
| WAF | Blocks common attacks and floods before they reach the app | Security groups see only IP and port |
| Service Connect | UI reaches the API by the name `api` though task IPs change | **Second internal ALB:** more cost |

### Three facts in our code that drive the design

1. **The API must be exactly one process.** `app/run_manager.py` keeps `_ACTIVE` and `_PROGRESS` in memory. A second copy would see a live run as `INTERRUPTED` and could start it twice, paying for the LLM twice. So: 1 uvicorn worker, 1 task, and deployments stop the old task before starting the new one.
2. **A restart does not lose work.** `PostgresSaver` stores state after each node. A cut-off run shows `INTERRUPTED` and **Continue run** resumes it. A run waiting for review is unaffected. The node that was cut off runs again from its start, so its LLM calls are paid again.
3. **The UI must stop calling `run_manager` directly in production,** otherwise the UI container becomes a second copy (fact 1). It calls the API over HTTP.

### Cost (us-east-1 estimate; confirm in the AWS Pricing Calculator)

| Item | About per day |
|---|---|
| Fargate: API 1 vCPU/2 GB, UI 0.5 vCPU/1 GB | $1.80 |
| NAT gateway + its public IP | $1.20 |
| ALB + 2 public IPs | $0.80 |
| RDS `db.t4g.micro` + 20 GB (from memory, not checked) | $0.50 |
| WAF: 1 web ACL + 4 rules (AWS changes this pricing on 1 Feb 2027) | $0.30 |
| **Total** | **about $5/day, $140-150/month** |

Extra: domain (yearly, non-refundable), logs, LLM usage. **These charges run even when nobody uses the app.** Most start at steps 3, 5 and 12, so do Part B and steps 1-2 first.

---

# Part B. Code Claude builds before you deploy

Estimate: about 15-30 minutes of Claude's time including test runs. Your part is reviewing it and approving any local Docker run.

### B1. FastAPI service (`api/`)

`api/main.py` (app, startup), `api/routes.py`, `api/schemas.py` (Pydantic), `api/security.py` (API key). Routes are thin wrappers around the existing functions in `app/run_manager.py`; no business logic moves.

| Method and path | Calls | Success |
|---|---|---|
| `GET /health/live` | nothing | 200 |
| `GET /health/ready` | `SELECT 1` | 200, or 503 |
| `GET /v1/scopes` | `list_scopes` | 200 |
| `GET /v1/models` | `model_catalog` options and defaults | 200 |
| `GET /v1/runs` | `list_runs` | 200 |
| `POST /v1/runs` | `start_run` | **202** + `run_id` |
| `GET /v1/runs/{run_id}` | `get_run_view` | 200 |
| `POST /v1/runs/{run_id}/decision` | `resume_run` | 202 |
| `POST /v1/runs/{run_id}/continue` | `continue_run` | 202 |
| `GET /v1/runs/{run_id}/claims/{claim_number}` | `get_claim_detail` | 200 |
| `GET /v1/runs/{run_id}/files/{key}` | `get_report_files` | 200 (file) |

| Decision | Why |
|---|---|
| 202 and then polling | A run takes about a minute, then waits for a person. An open HTTP request would time out |
| Plain `def` routes, not `async def` | `psycopg` is used synchronously here. In `async def` it would block the event loop; `def` routes run in a thread pool |
| 401 bad key, 404 unknown run, 409 wrong phase, 422 invalid input | `run_manager` raises only `ValueError` today. Add `RunNotFound` and `RunConflict` subclasses, so existing tests still pass |
| Models checked against the catalogue; tolerance must be finite and 0 or more | API input is untrusted, unlike a dropdown |
| `Idempotency-Key` on `POST /v1/runs` | The Service Connect proxy can retry. The same key returns the same run instead of paying twice |
| `X-API-Key`, constant-time comparison | Second lock behind the network rules |
| `/health/live` ignores the database | Otherwise a short database outage makes ECS kill a healthy task and cut off a run |

### B2. UI changes

- `ui/api_client.py`: same function names as `run_manager`, over `httpx`. HTTP 4xx becomes `ValueError`, so the tabs do not change.
- `ui/backend.py`: uses the API client when `RECON_API_URL` is set, otherwise `run_manager`. Local use and `tests/test_ui.py` keep working.
- **Model list comes from `GET /v1/models`.** `provider_status()` checks for `ANTHROPIC_API_KEY`, which the UI container will not have, so every model would show as inactive.
- **Reviewer name comes from the login.** Today it is typed, so anyone can approve as anyone. `ui/auth.py` verifies the ALB's signed `x-amzn-oidc-data` header (ES256 signature, expiry, and `signer` = our ALB ARN) once at session start, and uses the email as `reviewed_by`. Controlled by `AUTH_MODE=alb`; local stays typed.

### B3. Production fixes

- `app/logging_setup.py`, `run_manager._work`: log the exception type. Today a failed run logs only "run failed", and the reason is lost on restart.
- `app/db.py`: test connections before use, so an RDS restart does not leave dead ones in the pool.
- `sql/07_app_role.sql`: role `recon_app` that can read and write only the three run tables and create LangGraph's checkpoint tables. The app never uses the master user.
- Locked dependency versions per image. `requirements.txt` uses `>=`, so two builds could differ.

### B4. Containers and pipeline

- `docker/api.Dockerfile`, `docker/ui.Dockerfile`, `.dockerignore`: `python:3.12-slim`, non-root user ID 10001, no `.env`. The API image includes the AWS RDS certificate bundle at `/app/certs/global-bundle.pem`.
- `docker-compose.yml` for a local rehearsal.
- `.github/workflows/deploy.yml` (used in step 16).

### B5. Done when

- All 195 existing tests pass, plus new ones: every route and error code, missing key, repeated idempotency key, API client, forged/expired login header.
- `docker compose up` works through the UI: start, review, approve, download. **This uses your Anthropic key, so Claude asks first.**
- Stopping the API container mid-run gives `INTERRUPTED`, and Continue finishes it.
- Changes are committed and pushed once you approve.

---

# Part C. Deployment, step by step

**Rules for every step**
- Region: **us-east-1** throughout. If you prefer one nearer you, use it everywhere.
- Tag everything `Project = claim-recon`. *Why:* you find all of it at removal and see its cost.
- Keep a private note of IDs and ARNs. Never put passwords in it.
- Console labels change. If a button differs, look for the setting name.

## Step 1. Secure the account and set a budget

1. Sign in as root. Turn on **MFA** for root. Create no root access keys.
2. **IAM > Users > Create user** `recon-admin` with console access. Attach `AdministratorAccess` and `SignInLocalDevelopmentAccess`. Turn on MFA. Sign out of root and use this user.
3. **Billing > Budgets:** monthly cost budget of $50, email alerts at 50%, 80% and 100%.

**Why:** root cannot be restricted, so it is not for daily work. A budget only warns; it does not stop spending.
**Note:** companies use IAM Identity Center. We avoid it because joining an AWS Organization makes Free Plan credits expire at once. The Free Plan also limits services, so you may need the Paid Plan (remaining credits carry over).
**Check:** you are signed in as `recon-admin` with MFA.

## Step 2. Domain and certificate

1. **Route 53 > Registered domains > Register.** Turn auto-renew **off**. Confirm the verification email. A hosted zone is created for you.
   Domain bought elsewhere? Create a public hosted zone and copy its 4 name servers to your registrar.
2. **Certificate Manager (ACM) > Request > Public.** Name: `recon.yourdomain.com`. Validation: DNS. Click **Create records in Route 53**.

**Why:** login and data must be encrypted in transit. ACM certificates are free and renew themselves while the DNS record stays. DNS validation proves you control the domain.
**Watch out:** the certificate must be in the same region as the ALB.
**Check:** certificate status is **Issued**.

## Step 3. Network (VPC) - charges start

**VPC > Create VPC > VPC and more**

| Setting | Value |
|---|---|
| Name / CIDR | `recon` / `10.0.0.0/16` |
| AZs | 2 |
| Public subnets | 2 |
| Private subnets | 4 (2 for app, 2 for data) |
| NAT gateways | In 1 AZ (zonal) |
| VPC endpoints | S3 Gateway |
| DNS hostnames and resolution | Both on |

Rename the subnets `recon-public-a/b`, `recon-app-a/b`, `recon-data-a/b`. Then open the route table of each data subnet and delete the `0.0.0.0/0` route to the NAT, if present.

**Why:**
- A subnet is *public* only because its route table points to an internet gateway. Only the ALB and NAT live there.
- The database has no reason to reach the internet, so its subnets have no route out.
- The S3 gateway endpoint is free, and ECR image layers come from S3, so image pulls avoid NAT data charges.
- Real production: one NAT per AZ, so one AZ failing does not cut off the others.

**Check:** the VPC **Resource map** shows public subnets to the internet gateway, app subnet `a` to NAT, data subnets local only (plus S3).

## Step 4. Security groups (firewalls)

Create all six in the `recon` VPC first, then add rules, because they refer to each other. Remove the default "all traffic" outbound rule except on `recon-admin-sg`.

| Group | Inbound | Outbound |
|---|---|---|
| `recon-alb-sg` | 80, 443 from `0.0.0.0/0` | 8501 to `ui-sg`; 443 to `0.0.0.0/0` |
| `recon-ui-sg` | 8501 from `alb-sg` | 8000 to `api-sg`; 443 to `0.0.0.0/0` |
| `recon-api-sg` | 8000 from `ui-sg` and `admin-sg` | 5432 to `db-sg`; 2049 to `efs-sg`; 443 to `0.0.0.0/0` |
| `recon-db-sg` | 5432 from `api-sg` and `admin-sg` | none |
| `recon-efs-sg` | 2049 from `api-sg` | none |
| `recon-admin-sg` | none | all |

**Why:** rules name another *group*, not an IP, because task IPs change on every deployment. Each layer accepts traffic only from the layer before it. The ALB needs outbound 443 to contact Cognito; without it, login fails with a 500 error.
**Security group or network ACL?** Security groups are stateful (replies are allowed automatically) and attach to a resource. NACLs are stateless and attach to a subnet. We leave NACLs at default.

## Step 5. Database (RDS)

1. **RDS > Subnet groups > Create** `recon-db-subnets`: both data subnets.
2. **Databases > Create > Full configuration > PostgreSQL**

| Setting | Value | Why |
|---|---|---|
| Version | Latest 17.x | Mature major version, supported by our libraries |
| Availability | **Single-AZ, 1 instance** | Your choice. Multi-AZ adds a standby with automatic failover |
| Identifier | `recon-db` | |
| Master user | `recon_admin` | Setup only, never used by the app |
| Credentials | **Managed in Secrets Manager** | AWS creates and rotates it; you never see it |
| Class | `db.t4g.micro` | About 20,000 rows. Real production: size from metrics |
| Storage | gp3 20 GB, autoscaling to 50 GB | A full disk stops the database |
| Network | `recon` VPC, `recon-db-subnets`, **Public access: No**, `recon-db-sg` only, AZ `a` | Not reachable from the internet |
| Additional: **Initial database name** | `claim_recon` | Easy to miss. Blank means no database is created |
| Backups | 7 days | Allows point-in-time restore |
| Encryption, deletion protection | On | Encryption cannot simply be switched on later |

**Check:** status **Available**. Note the endpoint.

## Step 6. Secrets

First create a **new Anthropic API key** for production with a spending limit. *Why:* you can revoke it without breaking your PC.

**Secrets Manager > Store a new secret > Other type**

| Secret | Keys |
|---|---|
| `recon/prod/api` | `POSTGRES_PASSWORD`, `RECON_READONLY_PASSWORD`, `ANTHROPIC_API_KEY` |
| `recon/prod/internal` | `RECON_API_KEY` |

Use long random **letters and digits only** for the two passwords and the API key (step 7 puts one through `sed`). Do not reuse local passwords.

**Why two secrets:** the UI may read only `internal`. If the UI is compromised, it cannot reach the database or your Anthropic account. That is least privilege.
**Secrets Manager or Parameter Store?** Parameter Store is cheaper, but Secrets Manager has built-in rotation.

## Step 7. Load the schema and data

The database is private, so pgAdmin on your PC cannot reach it. Use CloudShell *inside* the VPC. *Why not open the database to your IP?* One wrong rule would expose it. A bastion server is the older answer, but it needs patching.

1. **S3 > Create bucket** `recon-setup-<random>`, block all public access. Upload `sql/01` to `07`.
2. **CloudShell > + > Create VPC environment:** `recon` VPC, subnet `recon-app-a`, group `recon-admin-sg`. File upload is disabled in this mode, which is why S3 is used. Its storage is deleted when the session ends.
3. Run (replace the three values):

```bash
BUCKET=recon-setup-xxxx
MASTER_SECRET=<ARN of the RDS-managed secret>
export PGHOST=<rds-endpoint> PGDATABASE=claim_recon PGUSER=recon_admin PGSSLMODE=require

aws s3 cp s3://$BUCKET/ . --recursive --exclude "*" --include "*.sql"
get() { aws secretsmanager get-secret-value --secret-id "$1" --query SecretString --output text | jq -r ".$2"; }
export PGPASSWORD=$(get "$MASTER_SECRET" password)
RO_PW=$(get recon/prod/api RECON_READONLY_PASSWORD)
APP_PW=$(get recon/prod/api POSTGRES_PASSWORD)

sed -i "s/REPLACE_WITH_READONLY_PASSWORD/$RO_PW/g" 02_readonly_role.sql
for f in 01_schema 02_readonly_role 03_seed_synthetic_data 06_hitl_migration; do
  psql -q -v ON_ERROR_STOP=1 -f $f.sql || break
done
psql -v ON_ERROR_STOP=1 -v app_pw="$APP_PW" -f 07_app_role.sql
psql -f 04_verify_seed.sql
```

**Check:** all 10 rows say `OK`. Then test the roles:
`PGUSER=recon_readonly PGPASSWORD=$RO_PW psql -c "DELETE FROM claim_itd_summary"` must **fail**.

**Why three database users:** `recon_admin` creates tables; `recon_app` writes run data; `recon_readonly` serves the LLM's tools, so even a manipulated model cannot change claims.
**Real production:** a migration tool such as Alembic, run by the pipeline.

## Step 8. Shared files (EFS)

1. **EFS > Create > Customize:** name `recon-outputs`, **One Zone** in AZ `a`, encryption on, automatic backups on. Mount target in `recon-data-a` with `recon-efs-sg`.
2. **Access points > Create:** path `/outputs`; POSIX user and group `10001`; creation owner `10001:10001`, permissions `750`.

**Why an access point:** it forces every connection to that folder and user ID, matching the container's non-root user. Without it, writes fail with "permission denied".
**Real production:** Regional EFS, which stores copies across AZs.

## Step 9. Container images (ECR)

1. **ECR > Create repository** twice: `recon-api`, `recon-ui`. Private, **tag immutability on**, scan on push on. Add a lifecycle rule to keep the last 10 images.
2. On your PC, **update the AWS CLI first**: you have 2.27.22, and `aws login` needs 2.32.0 or later. Then:

```powershell
aws login
$ACCOUNT = aws sts get-caller-identity --query Account --output text
$REG = "$ACCOUNT.dkr.ecr.us-east-1.amazonaws.com"
$TAG = git rev-parse --short HEAD
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin $REG
docker build --platform linux/amd64 -f docker/api.Dockerfile -t "$REG/recon-api:$TAG" .
docker build --platform linux/amd64 -f docker/ui.Dockerfile  -t "$REG/recon-ui:$TAG" .
docker push "$REG/recon-api:$TAG"
docker push "$REG/recon-ui:$TAG"
```

**Why:** the console cannot push images, so this is the one step that needs a terminal. `aws login` gives temporary credentials, so no permanent key sits on your PC. The tag is the git commit, so you always know which code is running. `latest` cannot tell you that or be rolled back reliably.
**Check:** both images are listed. Read the scan results.

## Step 10. IAM roles

**IAM > Roles > Create > AWS service > Elastic Container Service Task**

| Role | Permissions |
|---|---|
| `recon-api-execution` | `AmazonECSTaskExecutionRolePolicy` + `secretsmanager:GetSecretValue` on both `recon/prod/*` secrets |
| `recon-ui-execution` | Same managed policy + `GetSecretValue` on `recon/prod/internal` only |
| `recon-api-task` | `elasticfilesystem:ClientMount`, `ClientWrite` on the EFS ARN |

The UI needs no task role: its code calls no AWS service.

Inline policy pattern (use each secret's real ARN):
```json
{"Version":"2012-10-17","Statement":[{"Effect":"Allow",
 "Action":"secretsmanager:GetSecretValue","Resource":["<secret-arn>"]}]}
```

**Common interview question:** the **execution role** is used by ECS *before* your code starts (pull image, read secrets, write logs). The **task role** is used by *your code* while it runs.

## Step 11. Load balancer, login and WAF

Do these in order.

**11a. Target group.** EC2 > Target groups: type **IP addresses** (Fargate tasks have no instance ID), name `recon-ui-tg`, HTTP 8501, `recon` VPC, health check `/_stcore/health`. Register no targets; ECS will. Turn on stickiness, and set deregistration delay to 30 s.
*Why stickiness:* Streamlit keeps a session in one task's memory.

**11b. ALB.** Application Load Balancer `recon-alb`, internet-facing, both public subnets, `recon-alb-sg`.
- Listener 80: redirect to HTTPS 443.
- Listener 443: your ACM certificate. For now, default action = fixed response 403.
- Attributes: idle timeout **300 s** (keeps Streamlit's WebSocket open), deletion protection on, drop invalid headers on.

**11c. DNS.** Route 53 > hosted zone > Create record `recon`, type A, **Alias** to the ALB. *Why alias:* ALB IPs change; an alias follows them and is free.

**11d. Cognito.** Create a user pool, application type **Traditional web application**.
- Sign-in with email. **Self-registration off.** Afterwards set MFA **required** with authenticator apps.
- Return URL, all lowercase: `https://recon.yourdomain.com/oauth2/idpresponse`
- App client: has a client **secret**, authorization code grant, scopes `openid` and `email`.
- Check that a Cognito domain exists. Create a user for yourself with a verified email.

*Why self-registration off:* otherwise anyone on the internet can create an account and see claim data.

**11e. Login rule.** Listener 443 > Add rule: condition **Host header** = `recon.yourdomain.com`; actions **Authenticate (Cognito)** with scope `openid email` and session timeout 28800 s (8 hours; the default is 7 days), then **Forward** to `recon-ui-tg`.
*Why keep 403 as the default:* scanners that hit the ALB by IP get nothing.

**11f. WAF.** Create a regional web ACL `recon-waf` for the ALB: AWS managed **Core rule set**, **Known bad inputs**, **IP reputation list**, plus a **rate-based rule** (1,000 requests per 5 minutes per IP). Start in **Count** mode, and switch to **Block** after your step 15 tests show no false matches.
*Why Count first:* managed rules can block real users.

**Check:** `https://recon.yourdomain.com` shows the Cognito login. After login you get **503**. That is correct: there are no UI tasks yet.

## Step 12. ECS cluster and task definitions

1. **CloudWatch > Log groups:** `/ecs/recon-api`, `/ecs/recon-ui`, retention 30 days. *Why:* the default is to keep and charge forever.
2. **ECS > Clusters > Create** `recon-cluster`, Fargate, Container Insights on, default Service Connect namespace `recon`.
3. **Task definitions > Create**, both Linux/X86_64, Fargate:

| Setting | `recon-api` | `recon-ui` |
|---|---|---|
| Size | 1 vCPU, 2 GB | 0.5 vCPU, 1 GB |
| Task role | `recon-api-task` | none |
| Execution role | `recon-api-execution` | `recon-ui-execution` |
| Image | `...recon-api:<tag>` | `...recon-ui:<tag>` |
| Port mapping | 8000, name `api`, HTTP | 8501, name `ui`, HTTP |
| Stop timeout | 120 s | 30 s |
| Logs | `/ecs/recon-api` | `/ecs/recon-ui` |

API container health check (the slim image has no `curl`), start period 60 s:
`CMD-SHELL, python -c "import urllib.request as u; u.urlopen('http://localhost:8000/health/live', timeout=3)"`

API volume: EFS `recon-outputs`, the access point, root directory `/`, **transit encryption on, IAM authorization on**, mounted at `/app/outputs`.

**API environment variables**

| Name | Value |
|---|---|
| `POSTGRES_HOST` / `PORT` / `DB` | RDS endpoint / `5432` / `claim_recon` |
| `POSTGRES_USER`, `RECON_READONLY_USER` | `recon_app`, `recon_readonly` |
| `PGSSLMODE`, `PGSSLROOTCERT` | `verify-full`, `/app/certs/global-bundle.pem` |
| `INVESTIGATION_LLM_PROVIDER`, `REPORTING_LLM_PROVIDER` | `anthropic` |
| `INVESTIGATION_LLM_MODEL`, `REPORTING_LLM_MODEL` | `claude-haiku-5-5` |
| `INVESTIGATION_MAX_CONCURRENCY` | `4` |

**API secrets (choose ValueFrom):** `POSTGRES_PASSWORD`, `RECON_READONLY_PASSWORD`, `ANTHROPIC_API_KEY`, `RECON_API_KEY`. Format: `<secret-arn>:POSTGRES_PASSWORD::` (the two final colons are required).

**UI variables:** `RECON_API_URL=http://api:8000`, `AUTH_MODE=alb`, `ALB_ARN=<arn>`, `AWS_REGION=us-east-1`, `TOLERANCE_LIMIT=5.00`. **UI secret:** `RECON_API_KEY`.

**Why `verify-full`:** `require` encrypts but does not check who you are talking to. `verify-full` also checks the server's certificate and name.
**Watch out:** secrets are read only when a task starts. After changing one, use **Force new deployment**.

## Step 13. API service (always before the UI)

**Cluster > Services > Create**

| Setting | Value |
|---|---|
| Task definition / name | `recon-api` / `api` |
| Desired tasks | **1**, no auto scaling |
| Deployment | Rolling, **minimum healthy 0%, maximum 100%** |
| Availability Zone rebalancing | **Off** (not supported with maximum 100%) |
| Circuit breaker with rollback | On |
| Network | `recon-app-a`, `recon-api-sg`, **public IP off** |
| Service Connect | **Client and server**, namespace `recon`, port `api`, DNS name `api`, port 8000, request timeout 60 s |
| Load balancer | None |

**Why 0%/100%:** ECS normally starts the new task before stopping the old one, giving two API processes for a while (fact 1). This order means a short API outage per deployment. Deploy when no run is active.
**Why no load balancer:** the API is private. Only the UI can reach it.

**Check:** the task is **Running** and **Healthy**. From the CloudShell VPC environment, using the task's private IP:
```bash
curl http://<task-ip>:8000/health/ready                        # 200
curl -i http://<task-ip>:8000/v1/scopes                        # 401, no key
KEY=$(aws secretsmanager get-secret-value --secret-id recon/prod/internal --query SecretString --output text | jq -r .RECON_API_KEY)
curl -H "X-API-Key: $KEY" http://<task-ip>:8000/v1/scopes      # 6 scopes
```

| If the task stops | Look at |
|---|---|
| `ResourceInitializationError` on secrets | Execution role policy, secret ARN, NAT route |
| `CannotPullContainerError` | NAT route, outbound 443, image tag |
| EFS mount timeout | `efs-sg` 2049, `api-sg` outbound, mount target AZ |
| Database timeout / password failed | `db-sg` / secret differs from the password set in step 7 |

## Step 14. UI service

Same as step 13, except: task `recon-ui`, name `ui`; default deployment **100%/200%** (no downtime; users reconnect); `recon-ui-sg`; Service Connect **client only**; load balancer `recon-alb`, existing listener 443, existing `recon-ui-tg`; health check grace period 60 s. Auto scaling: 1 to 3 tasks at 60% CPU.

**Why API first:** a Service Connect client can only resolve names that existed when its task was deployed. If `api` cannot be resolved, force a new UI deployment.
**Why the UI can scale but the API cannot:** the UI holds only session state, which stickiness handles.

**Check:** the target is **Healthy** and the site loads after login.

## Step 15. First production run

1. Open the site in a private window. Log in with MFA.
2. Run TPA01/CL100 with Haiku. This uses your Anthropic key.
3. Expect **353 claims, 43 exceptions**.
4. Refresh during review: the run is still there.
5. Edit one claim, send two back with feedback, then approve. The reviewer must be your login email.
6. Download all 5 files.
7. Review WAF matches in Count mode, then switch to **Block** and retest.

## Step 16. Automatic deployment (CI/CD)

1. **IAM > Identity providers > Add > OpenID Connect:** URL `https://token.actions.githubusercontent.com`, audience `sts.amazonaws.com`.
2. **GitHub > Settings > Environments:** create `production` with yourself as required reviewer (availability for private repositories depends on your GitHub plan). Limit it to `main`.
3. **IAM role** `recon-github-deploy`, trusting that provider with these conditions:
   - `aud` = `sts.amazonaws.com`
   - `sub` = `repo:QuantaEvo@<owner-id>/claim_recon@<repo-id>:environment:production`

   Repositories created after 15 July 2026 include these IDs; older ones use `repo:QuantaEvo/claim_recon:environment:production`. GitHub's docs show the ID format only for branches, so if AWS refuses the role, compare with the `sub` in the failed CloudTrail event.
4. Role permissions: push to the two ECR repositories (`ecr:GetAuthorizationToken` on `*`); `ecs:RegisterTaskDefinition` and `ecs:DescribeTaskDefinition` on `*`; `ecs:UpdateService` and `ecs:DescribeServices` on the two services; `iam:PassRole` on only the three `recon-*` task/execution roles.
5. Workflow: tests, build, push with the commit tag, your approval, deploy API, wait until stable, deploy UI.

**Why OIDC:** GitHub gets credentials that last minutes, so there is no AWS key to leak. The `sub` condition stops every other repository.
**Why limit `PassRole`:** otherwise the pipeline could attach an admin role to a container and take over the account.

## Step 17. Monitoring

1. **SNS > Topic** `recon-alerts`. Add an email subscription and **confirm the email**.
2. **CloudWatch log metric filter** on `/ecs/recon-api`: `{ $.message = "run failed" }`, metric `RunFailed`.
3. **Alarms** to that topic:

| Alarm | Condition | Meaning |
|---|---|---|
| UI unhealthy | `UnHealthyHostCount` >= 1 for 5 min | Users may see errors |
| UI errors | `HTTPCode_Target_5XX_Count` > 5 in 5 min | App bug |
| API down | `RunningTaskCount` < 1 for 5 min, missing data = bad | Nothing can run |
| Run failed | `RunFailed` >= 1 | Look at the logs |
| Database disk | `FreeStorageSpace` < 4 GB | Will stop when full |
| Database CPU | > 80% for 15 min | Undersized or bad query |

**Why:** users should not be your monitoring. Alert only on what someone must act on. Logs use an allow-list of fields, so claimant names and keys do not reach CloudWatch.

---

# Part D. Verify and learn

### Failure drills (the best interview stories)

| Drill | Expected |
|---|---|
| Stop the API task during **investigation** | ECS starts a new one; run shows `INTERRUPTED`; **Continue run** finishes it |
| Stop the API task during **review** | Nothing lost; approve as normal (state in RDS, files on EFS) |
| Deploy an image tag that does not exist | Circuit breaker rolls back to the working version |
| Restore RDS to a point in time as a new instance | Data is there. An untested backup is not a backup. **Delete the copy afterwards** |
| Connect from your PC to the RDS endpoint | Times out |

### Interview answers

- **Describe the architecture.** "HTTPS comes in through Route 53 to an ALB with WAF and Cognito. It forwards to Streamlit on Fargate, which calls a private FastAPI service running the LangGraph agents. State is in RDS, reports on EFS, secrets in Secrets Manager. Only the ALB accepts internet traffic."
- **How does human approval survive a restart?** "LangGraph `interrupt()` pauses the graph and `PostgresSaver` stores its state. No process waits. Approval resumes from the database, even days later."
- **Why can't the API scale out? How would you fix it?** "Run tracking is in memory. I would put runs on SQS, use separate worker tasks, and store progress and a lease per run in PostgreSQL. Then the API is stateless and scales."
- **Why FastAPI between the UI and agents?** "Other systems can use it, UI and agents deploy separately, and the UI never holds database or LLM credentials."
- **What if the LLM fails or is wrong?** "A deterministic rule engine classifies the claim on failure and flags disagreement. Numbers come from SQL, never from the model, and a person approves."
- **What about prompt injection?** "Tools are fixed, parameterised queries bound to one claim, run by a read-only database user."
- **How do you roll back?** "Select the previous task definition revision; images are immutable. Database changes must be backward compatible, because they do not roll back with the code."
- **What are RTO and RPO here?** "RTO is time to recover; RPO is data you can lose. Point-in-time restore typically loses about 5 minutes. Recovery is manual here, so I would measure it in the drill. Multi-AZ improves both."
- **How would you cut cost?** "Smaller tasks first, Savings Plans for steady load, stop non-production at night. NAT is a large fixed cost."
- **What is missing for real production?** "Multi-AZ, infrastructure as code (Terraform), a staging environment, S3 for reports, ALB access logs, LLM token tracking, a logout button, and a data agreement with the LLM provider before using real claims."

---

# Part E. Remove everything

**Only pausing?** Set both services to 0 tasks (and the UI's auto scaling minimum to 0), and stop RDS (AWS restarts it after 7 days). NAT, ALB and WAF still charge.

Save any reports and screenshots first. Delete in this order, because later items are blocked by earlier ones:

1. **GitHub:** disable the workflow, so nothing is redeployed.
2. **ECS:** delete services `ui` and `api`, then the cluster. Deregister task definitions. Delete the `recon` namespace in **Cloud Map** if it remains.
3. **WAF:** remove the ALB association, delete the web ACL.
4. **ALB:** turn deletion protection off, delete the ALB, then the target group.
5. **RDS:** turn deletion protection off and delete. **Untick final snapshot and untick retain automated backups.** Delete the drill copy, manual snapshots and the subnet group.
6. **EFS:** delete the file system. Then in **AWS Backup**, delete its recovery points; they outlive the file system and still cost money.
7. **CloudShell:** delete the VPC environment. Its network interface blocks VPC deletion.
8. **NAT gateway:** delete it and wait for **Deleted**. Then **EC2 > Elastic IPs > Release**. An unattached IP is still charged.
9. **VPC:** remove the rules in the six security groups that refer to each other, then delete the VPC (this takes subnets, routes, gateway and endpoint).
10. **Cognito:** delete the domain, then the user pool.
11. **ECR** repositories, **S3** bucket (empty it first), **Secrets Manager** secrets (7-day minimum waiting period).
12. **CloudWatch** alarms, metric filter and log groups (including `/aws/ecs/containerinsights/...`), and the **SNS** topic.
13. **ACM** certificate. **Route 53:** delete the records, then the hosted zone (monthly charge). The domain stays yours until it expires; confirm auto-renew is off.
14. **IAM:** the `recon-*` roles and the GitHub identity provider. Keep `recon-admin` and the budget until the last bill.
15. **Anthropic console:** revoke the production key.

**Confirm nothing is left**
- **Resource Groups > Tag Editor:** all regions, tag `Project = claim-recon`: empty, apart from secrets awaiting deletion.
- Look directly at EC2 (Elastic IPs, load balancers, network interfaces), RDS snapshots and AWS Backup, since untagged items do not appear above.
- **Billing > Cost Explorer**, daily view by service, after 2 days: close to $0. Check again at month end.

---

# Definition of done

- [ ] Part B tests pass and the local Docker rehearsal works
- [ ] Steps 1-17 done, each **Check** confirmed
- [ ] Production run gives 353 claims, 43 exceptions and 5 files, with your email as reviewer
- [ ] All five failure drills behave as expected
- [ ] Part E finished and daily cost back near $0

**Facts checked in official docs (Dec 2026):** ALB/Cognito setup, ALB and WAF prices, CloudShell VPC limits, `aws login`, ECS deployment settings, Service Connect, EFS permissions, GitHub OIDC format. **Checked in third-party sources only:** NAT and Fargate prices. **Not checked:** RDS price and exact console labels.
