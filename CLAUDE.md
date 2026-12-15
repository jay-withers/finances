# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with
code in this repository.

`README.md` covers *why* and how to run it. This file covers the traps.

## What this repo does

A household finance tracker (savings pots, payday transfers, debt, renewals, wealth)
replacing `Finances_3.xlsx`. One container app (`finances serve`) and one
scheduled job (`finances digest`, Sundays 17:00 UTC) on the **shared** Container
Apps environment from
[jay-withers/azure-container-apps](https://github.com/jay-withers/azure-container-apps),
with its own identity, Key Vault and storage account. Shaped like
[health](https://github.com/jay-withers/health): when in doubt, follow it.

## Decisions not to re-litigate

### Money and the document

- **Money is integer pence, everywhere.** `money.py` is the only place a
  decimal string becomes a number. No `float`, and no `Decimal` either: it
  serialises as a string and invites mixed arithmetic.
- **Nothing derived is stored.** Balances, totals and the attention list are
  computed in `calc.py` from the document. The spreadsheet drifted £28 because
  it kept pot contributions in two places. Never add a stored total.
- **Pots own a ledger; a balance is the sum of its entries.** The spreadsheet's
  month-end balances were imported as one `opening` entry per pot.
- **Ids are short random strings** (`new_id()`), not sequential, so two tabs
  can't mint the same id.
- **A money-out line's category is `Line.group`, not `Line.category`.**
  `category` already held the purpose (bills/savings/spends/debt) when
  categories arrived, and renaming a stored field breaks a rollback. An
  unchosen category is guessed from the name (`model.suggest_category`) every
  time it is read and never stored, so a better guess reaches old lines. The
  form's "not chosen" option posts `guess`, not an empty value: FastAPI reads
  an empty field as a missing one, which means "keep what is stored". A
  release from before `group` would drop the chosen categories, so once one
  is chosen its selfcheck round trip fails and a deploy or rollback to it
  fails the smoke test, as for any new stored field.
- **A money-out line has no purpose to choose; its category says it.** Debt &
  credit is debt and Savings & overpayments is savings. `Line.category` and
  `debt` are still stored, kept in step by `set_group`, for a release from
  before categories to read, and an old line's debt or savings purpose is its
  fallback category. An old line marked spends has no such category, so it
  goes where its name says (else Other) and a save writes it back as bills.
  A page from before categories posts a purpose or the debt tick box: debt
  and savings still set the category, bills and spends change nothing. Pots
  keep their purpose (bills/savings/spends/debt):
  they have no category, and `calc.pot_part` maps them into "where the
  income goes".
- **A debt's left and paid figures are worked out; only "left now" is typed.**
  Monthly payments are assumed made on the end date's day of month. On a line
  linked to a pot, the total is what the pot must clear at the end, so payments
  don't reduce it. A debt line's "left now" (`left_pence` and `left_on`, only
  what was typed and when) overrides that, and counts down from that date. On a
  linked line it stops at the end date, and what is owed then is the pot's
  target. An edit to what it counts down by (amount, end date, active, paid
  off, pot) re-bases the two (`calc.standing_left`), so past payments stand.
  Debt pots have no override: their ledger is the truth. A link from an inactive or non-debt line, or to a pot that isn't
  debt, is ignored rather than rejected, and such a line doesn't keep the pot
  from another. Paying off can't be worked out (a pot spent on the debt looks
  unsaved), so `paid_off` is ticked, stored as None when not.
- **A typed figure with no end date may move its payment day.** The day comes
  from `left_on`, so re-basing after an edit (a month-end date, or a line
  switched back on) can shift it. Only a figure and a date are stored.
- **"Where the income goes" is the categories plus spends, and the bar
  colours only four.** Fourteen parts can't each have a hue colour-blind
  readers can tell apart, so `calc.BAR_PARTS` (debt, spends, savings,
  housing, validated as adjacent pairs in that order with the grey last)
  have colours and the rest fold into one grey "Everything else". The list
  and the email name every part. A fifth colour needs the dataviz palette
  validator run on the new order.
- **The payday remainder is not the plan's spare.** The last transfer
  without an amount shows `calc.payday_remainder`: the active money-in
  lines switched on for payday (`Line.funds_payday`, set on the payday
  page) less every transfer with an amount. The outgoings don't come into
  it, since they are paid from where the transfers send the money.
  `summary().spare` (Monthly, Insights, the digest) counts every active
  income line and the outgoings, and ignores the toggles. The toggle form
  posts an `income_<id>` marker per row beside the checkbox, since an
  unticked box posts nothing. The stored field is `Line.skips_payday`,
  None for on (read `funds_payday`, write `set_funds_payday`), because
  appkit's round trip lets an older release drop an empty value but not a
  `true` or `false`: a rollback to a release from before it fails the
  selfcheck only once a source is switched off, as for `group`. So a
  stored `false` reads as None, and a line moved to money out loses it.
- **The payday page is one form**, so no button drops what was typed elsewhere on
  it. Its first button is the one Enter presses, so it must stay the harmless
  one (it saves settings and never records a payday).
- **The payday page's script only displays totals**, added up from the boxes in
  whole pence. The server's sum is the one that counts. What is left
  (`calc.payday_remainder`) is never repeated in the script: it shows "—" from
  when a box it depends on changes until the page is saved.
- **Input is checked in `api/forms.py`, not in the model**, so a stored document
  with an odd value still loads.
- **`calc`'s savings total includes archived pots that hold money**, so it agrees
  with "By month" and Insights. New ones can't be archived until empty.
- **A save's confirmation is a cookie, not a query string.** The address
  can then never put text on a page. `main._say_once` clears it after one
  page is shown. The digest's links still point at the section roots.
- **Money wraps nowhere.** The `money` filter puts a word joiner after the
  minus so a browser won't break "-£1,234" in two; tests strip `\u2060`.
- **There is no database.** The whole document is one JSON blob, read whole and
  written whole. A Postgres server would bill ~£13/month for tens of kilobytes.

## Storage: the inversion from repo-agent

`store.py` comes from health (which adapted repo-agent's), and **the error
handling is deliberately the opposite of repo-agent's**: reads raise, writes
raise, and the only tolerated absence is a blob that has never existed. An
empty document returned on a bad read would show the savings as zero and the
next save would write that back.

- **Every write carries the ETag from its read.** No ETag means create-only.
  A lost race is `ConflictError`, and `update()` retries once against the newer
  document. Two people share the passcode, so this race is real.
- **`update(change)` may call `change` twice**, so it must be pure: no I/O, and
  no `new_id()` for anything outside the document it is handed.
- **The storage account has `prevent_destroy` and a `CanNotDelete` lock.** The
  pipeline can create the lock but not remove it; that is github-repos'
  `manual-remove-lock` workflow, run by hand. While it stands, ARM deletes of
  anything in the account fail, containers included.
- `tests/test_store.py` covers all of this against a fake `BlobClient`. A change
  to `store.py` needs a test there.
- **`integrity.check` is the document's rules** (unique ids, no orphaned entry or
  snapshot, a payday run names only live entries, one run per month, a spend is
  never positive and a deposit or payday never negative). `store.save` refuses a
  change that adds one (an old one is tolerated), the deploy selfcheck runs
  appkit's round trip (will this release drop a stored value?) but not the
  rules, which a deploy can't affect, and the backup judges the copied bytes
  nightly. **A new rule should hold for the live document**, or the backup
  fails every night until it's fixed: add it with the route change that keeps
  it, and fix any stored violation first. Problems name ids, never an
  amount, a name or a note: they reach Log Analytics.

## Shared code: appkit, and the copies that remain

[jay-withers/appkit](https://github.com/jay-withers/appkit) holds what career,
finances and health used to copy: `appkit.headers` (security headers and the
CSP nonce), `appkit.csrf` (refuses cross-site POSTs, and the login form's
`csrf_token`, checked before the passcode; tests sign in through
`login_data()`), `appkit.manifest` (`/manifest.json`, opening on `/`),
`appkit.passcode` (`api/deps.py` only names the cookie),
`appkit.keyvault` (`settings.py` keeps `Settings` and the cached
`secret`/`optional_secret`/`credential` wrappers the tests clear),
`appkit.backup` and `appkit.selfcheck` (`backup.py` and `selfcheck.py` keep
what is finances'). It is pinned by tag in `pyproject.toml`'s
`[tool.uv.sources]` (the builder image carries git). **Fix a bug in those in
appkit, with its regression test there**; Renovate then raises the tag bump
here, `uv lock` included. appkit's loggers aren't `finances`, so their lines reach
Log Analytics as console logs, not App Insights traces.

The rest are still copies, each with a header naming where it came from. Fix a
bug in every copy.

- `telemetry.py`: from health ← repo-agent ← market-agent.
- `mailer.py`: from market-agent. security-testing's `mailer.py` is adapted
  from this one ("fix contract bugs in both").
- `scripts/check-tf-standards.sh`: shared verbatim with the Terraform repos.

The smoke test is not a copy: `make smoke` fetches `scripts/smoke.sh` from
jay-withers/workflows at the commit `cd-publish.yml` pins
`container-apps-deploy.yml` to, so change it there. `browser-check: true`
there also loads the login page in Chromium on every release and rolls back
on a console error. `/healthz` and `/readyz` come from `appkit.health`
(`api/main.py`'s `_ready` is finances' readiness read).

## The passcode gate

One shared passcode (`APP-PASSCODE` in Key Vault) and an HMAC-signed cookie
lasting thirty days. Not Entra: Container Apps auth needs `azapi`, which the
estate doesn't use, and the data is a household's, not a person's. **The gate
defaults on, so a missing passcode fails closed.** The cookie key derives from
the passcode unless `COOKIE_SECRET` is set, so rotating the passcode signs
everyone out.

Every inline `<script>` needs `nonce="{{ request.state.csp_nonce }}"`, and
templates must have no `on*=` attributes (a nonce can't cover them). The
security-testing scan reports any missing header.

## Secrets and settings

Secrets resolve from the environment, then `.env`, then Key Vault
(`secret("RESEND-API-KEY")` reads `$RESEND_API_KEY` first). That is what makes
`make run` work with no Azure, and why Terraform creates **no**
`azurerm_key_vault_secret` and no Container Apps Key Vault reference: `make
secrets` prints the `az` commands to set them by hand.

`selfcheck.SECRETS` / `OPTIONAL_SECRETS` must list every secret the digest
reads, and `BACKUP_SECRETS` every secret the backup job reads (checked only in
the job given `BACKUP_BUCKET`, so the digest doesn't need the R2 keys).
`selfcheck` runs on every deploy, so **keep it free of side effects**: no
email, no writes.

## The CLI and its workloads

`finances serve|digest|backup|import|show|seed|selfcheck`, one console script.

- **Terraform sets no `command`.** The Dockerfile's `ENTRYPOINT` names the
  script and `args` picks the subcommand. market-agent took a full outage in
  September 2026 from a stale `command` under `ignore_changes`.
- `import` is the one-off spreadsheet migration (`make import FILE=...`, local
  by default, `REMOTE=1` for the blob). It has run. Its tests against the real
  spreadsheet skip because the file was removed once the import was verified;
  the rest run against a synthetic workbook `tests/test_importer.py` builds in
  the sheet's layout (plain values, at the cell addresses `reconcile()` reads).
  Don't build on it.
- `seed` writes invented sample data and refuses to run when
  `STATE_CONTAINER_URL` is set.
- **The digest tells the app's story, not its own.** Its attention list is
  `calc.attention` (Today's), its income split `calc.income_split`
  (Insights') and its money out by category `calc.outgoings_by_category`
  (In / Out's), so compute a new figure for it in `calc.py`, never in
  `digest.py`.
- **The digest logs a line on every run, including a quiet one.** The platform
  can see a crashed job but not a schedule that never fired, so silence must
  never be a normal outcome. `mailer.send` never raises, for the same reason.
- **`/healthz` answers from memory; `/readyz` reaches the document.** A liveness
  probe that touched storage would turn a blob blip into a restart loop.
  `/healthz` must keep reporting `version` from `IMAGE_TAG`: the smoke test
  checks it. The tag, trimmed, shows beside the name in the header of every
  signed-in page (the `app_version` template global and `base.html`'s
  `version` block), and nothing when it is unset or blank. Not on the sign-in
  page (`login.html` empties the block; a new public page should too). That is
  a choice about the page, not a secret, since `/healthz` reports it to anyone.

## Deploys: az cli, not terraform apply

Terraform creates the app and job on dev-containers' `placeholder:latest`, never
a guessed release tag. After that, `image` **and the whole `env` map** sit under
`ignore_changes` and `make deploy IMAGE_TAG=vX.Y.Z` owns them. So a change to
any value in `common_env` needs a `make deploy` to reach a running revision,
even though `terraform plan` shows no diff. Moving tags (`latest`, `main`) are
rejected: Container Apps makes no new revision for an unchanged template.

On merge, `cd-tag` tags a release and calls `cd-publish` when `src/`,
`Dockerfile`, `pyproject.toml` or `uv.lock` changed (keep that list in step with
`ci-container-build.yml`'s filter and the Dockerfile's `COPY` lines).
`cd-publish` pushes the image and deploys it to dev through the shared
`container-apps-deploy.yml`: `make deployed-tag`, `make deploy`, `make smoke`
(the app's `/healthz` and `/readyz`, then one `selfcheck` run of the job), and a
rollback to the recorded tag on failure, raising a `deploy-failed` issue.
Rolling back moves the image only, so **a release must not change the stored
document in a way the previous version can't read.**

## Terraform

- The environment and Application Insights are resolved **by name**
  in `data.tf`, never by remote state. The resource group is github-repos'
  (`create_resource_groups`), read by data source. Only `dev` exists, because
  a plan against an environment the platform hasn't applied fails.
- File layout is enforced by `scripts/check-tf-standards.sh`:
  `locals`/`variable`/`output`/`data` blocks in matching files or topic-scoped
  variants (`main.container-apps.tf`, `variables.optional.tf`), and
  `terraform{}`/`provider{}` in `versions.tf`. Required inputs go in
  `variables.required.tf`.
- `.terraform.lock.hcl` needs hashes for linux_amd64, linux_arm64 and
  darwin_arm64, or CI's `init` rewrites it and pre-commit fails.
- **Grants go to explicit object IDs** (`key_vault_administrator_object_ids`),
  never to "whoever applies", or every pipeline run would try to move them to
  itself. They aren't committed: CI reads
  `TF_VAR_KEY_VAULT_ADMINISTRATOR_OBJECT_IDS`, which github-repos sets on the
  `dev` environment, and a local plan needs it exported.
- The custom domain is a local `make apply` plus `make bind-domain`
  (provider bug #27362). Its DNS records live in jay-withers/cloudflare's
  `app_domains`, and must resolve before the apply that issues the certificate.
- The digest cron (`digest_cron_expression`) is UTC, and
  `schedule_trigger_config` is ForceNew: changing it replaces the job, which
  then runs the placeholder until the next deploy. Re-run `cd-publish` with
  the current tag after any apply that creates or replaces a workload.

## Testing

`make test` is pytest, flat `tests/`, one file per module. `filterwarnings =
["error"]`, with one ignore for starlette's `TestClient` import (health and
market-agent carry the same one).

- `conftest.py` clears `STATE_CONTAINER_URL`, `KEY_VAULT_URI` and
  `APPLICATIONINSIGHTS_CONNECTION_STRING`, stubs `.env`, points
  `LOCAL_STATE_PATH` at a tmp file and clears the `settings()`/`secret()`
  caches around every test. A test that sets one of those must clear the cache
  itself.
- `TestClient` uses `https://testserver`. The session cookie is `Secure`, and
  over http every gated request would 303 and look like a bug in the gate.
- The `doc` fixture is a small document with round numbers, built for
  assertions. It is deliberately not `seed.py`'s sample.
- **Browser tests live in `tests/e2e/`** (Playwright, through
  `appkit.testing`): the real app under uvicorn on a free port, against a
  document `finances seed` writes to a temp dir, driven by Chromium. They
  sign in, open every screen in `PAGES` and a pot, record a payday and add a
  pot. An autouse fixture fails any journey that leaves a console error; a
  CSP block is one, so **an inline script without its nonce fails here**.
  Add a new screen to `PAGES`. The server is session-scoped and starts
  before `_isolated`, so its `env` sets the Azure variables empty itself
  (empty, not removed, or `Settings` would read a `.env`). Journeys share
  one document, so make what a test writes unique. Locally they skip without
  Chromium (`make e2e` installs it); CI installs it (ci-python's
  `playwright: true`) and fails rather than skips.
- `.env` is stubbed at `appkit.keyvault.dotenv`, where the lookup happens.
  `settings.dotenv` is only a re-export, so stubbing it stubs nothing
  (`test_settings.py` holds the regression).
- **Money, the derived figures and the document's JSON round trip have
  Hypothesis property tests** (the `# --- properties` blocks in
  `test_money.py` and `test_calc.py`, and `test_model.py`). They found three
  real bugs on day one (an overflow in `parse_money`, and two inputs that made
  `annualised_growth` fail a valuation's save), so add one when a function
  has an invariant rather than only examples. A counter-example it finds
  becomes an `@example` beside it. `conftest.py` loads the `dev` profile
  locally (100 random examples) and, under `CI=true`, Hypothesis' own
  derandomized `ci` profile raised to 1000 examples, so a required check
  never fails on one run's draw. Both have no deadline and the
  function-scoped-fixture health check off (`_isolated` is autouse). So **a
  property test takes no fixtures**: one `doc` would be shared, and mutated,
  across all its examples.
- **Total coverage must stay at 90% or more** (`coverage-min` in
  `ci-python.yml`), and so must the lines a PR changes. The table is in the
  job summary, not a PR comment. `pytest-cov` is not a dependency; the shared
  workflow injects it. For a change to the blob path, the fake `BlobClient` in
  `test_store.py` is the right test, since it checks what the code sends, not
  that a mock was called.

CI gates three more things, all inside `test / Test`: mypy over `src/` and
`tests/` (`[tool.mypy]` in `pyproject.toml`, so `make typecheck` runs the same
check), ruff (`ruff check` and `ruff format --check`, the same ruff `make lint`
runs) and the two coverage floors above. Don't meet either floor with a test
that only asserts a mock; test the behaviour.

## Docker

- Both stages come from `jay-withers/dev-containers`: `python-app-builder` and
  `python-app`, which **must be the same version**. The builder is built FROM
  the runtime, so they share one interpreter; a mismatch once gave health an
  image with no site-packages on `sys.path`.
- Build `--platform linux/amd64` (the Makefile does). Container Apps is
  amd64-only.

## CI

Every workflow is a thin caller of
[`jay-withers/workflows`](https://github.com/jay-withers/workflows), pinned by
SHA with the tag as a comment:

- `ci-pre-commit` (`pre-commit / Pre-commit`), `ci-python` (`test / Test`,
  on `mise.toml`'s Python), `ci-codeql`.
- `ci-terraform`: validate (`terraform / Terraform`), then a dev plan commented
  on the PR, behind the always-reporting `terraform-plan` gate.
- `ci-container-build`: builds the image behind the `container-build` gate,
  and checks its Python is the one `mise.toml` pins, which local runs and CI
  test on (workflows v1.35.0+; `mise.toml` is in its path filter).
- `cd-tag` → `cd-publish`, as above.
- `cd-terraform`: plans dev on merge. A plan with changes opens a
  `terraform-pending` issue, and the user applies by running `cd-terraform`
  from the Actions tab. Never `make apply` except for the custom domain or a
  grant outside `rg-finances-dev`.
- `schedule-drift`, `manual-terraform-unlock`: the estate's standard pair.

Required checks are set in github-repos, not here.

## The backup job: keep these true

`finances backup` (backup.py, main.container-apps-job.backup.tf) runs
appkit's backup job over finances' one document.
README's Backups section covers setup and restoring.

- **Copy bytes, not the model.** `store.load_raw` returns the blob exactly as
  stored. Round-tripping through `Document` would back up what *this* version
  writes, and a field it drops would be lost from every copy.
- **Never delete from the bucket here.** R2's lifecycle rules (cloudflare
  repo) are the only retention. The R2 token is Object Read & Write on that
  one bucket.
- **The owner's private key never goes near Azure or CI.** The drill key is
  separate, and readable only by what can already read the blob.
- The R2 keys and the drill key are in `selfcheck.BACKUP_SECRETS`, checked
  only in the job given `BACKUP_BUCKET`. Set them before the first release
  that has the job, or its selfcheck fails the smoke test and rolls back.
- **A rollback to a release from before the job** leaves the job running an
  image with no `backup` subcommand. It fails every night, and the
  job-failure alert says so, until a release with it deploys again.

## Commit messages

Conventional Commits, enforced by commitlint. `no-commit-to-branch` blocks
direct commits to `main`.
