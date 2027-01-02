# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with
code in this repository.

`README.md` covers *why* and how to run it. This file covers the traps.

## What this repo does

A household finance tracker (savings pots, payday transfers, debt, renewals, wealth)
replacing `Finances_3.xlsx`. One service (`finances serve`) and two scheduled
jobs (`finances digest`, Sundays 17:00 UTC, and the nightly `finances backup`) on
Google Cloud Run, in its own project (`jaywithers-finances-dev`, from gcp-landingzone) with its own
service account, Secret Manager secrets and state bucket. It moved from Azure
Container Apps in December 2026. Shaped like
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
- **An entry counts from its own day** (`calc.counts`, the only place that says
  so). Until then every balance leaves it out and shows it beside, from
  `calc.still_to_come`, in and out apart (`all_still_to_come` for every pot
  together, without transfers): so a balance needs `today`, a ledger lists it apart, and
  a pot with one can't be archived. A transfer may move only the pot's
  lowest balance from its date on (`calc.movable`), so it never shorts an entry
  booked after it.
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
  from another. A paid-off line's link still counts then, until another debt
  takes the pot or it is unlinked, or its top-up would start again. Deleting the
  line does start it, and its confirm step says so. Paying off can't be worked out (a pot spent on the debt looks
  unsaved), so `paid_off` is ticked, stored as None when not. Ticked, the line
  leaves every total (`Line.counted`), whatever its category becomes, and its pot, or a debt pot ticked itself,
  leaves payday (`calc.payday_pots`). Past the end date a debt keeps counting,
  and Today asks, until someone ticks it.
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
- **A payday run's `month` is not always its date's month.** One missed is asked
  for (`calc.payday_waiting`) until the next month's payday on the 28th, and
  recorded late it keeps the date it was done. The page always posts the `month`
  it is headed with, and that one counts (`routes._paid_month`): for a date in it,
  or one in the month after, before that month's own payday, while the page's
  month has no payday of its own. Any other date asks first, naming both
  months, and nothing is stored; a month recorded since the page was opened is
  shown instead. A question across two years names them, and so do the pages
  and the confirmation that follow (`years`). Only a page from before it posted `month`
  goes by its date. A month with no
  payday recorded in the year before it is never called missed.
- **Removing a payday removes its run and the entries it still names.** A top-up
  already deleted from a ledger isn't taken out twice, and a run changed since
  the page was opened (`_seen`) is shown again first.
- **The payday page is one form**, so no button drops what was typed elsewhere on
  it. Its first button is the one Enter presses, so it must stay the harmless
  one (it saves settings and never records a payday).
- **The pots' step on the payday checklist is this month's top-ups**: the boxes'
  total, which are the recorded payday's once there is one, never a figure of
  its own to type. The plan (`summary()`) keeps the usual amounts.
- **The payday page's script only displays totals**, added up from the boxes in
  whole pence. The server's sum is the one that counts. What is left
  (`calc.payday_remainder`) is never repeated in the script: it shows "save to
  update" from when an amount it depends on changes until the page is saved,
  and "—" while one is wrong.
- **An add form sent twice adds once** (`routes._add_once`, `_form.html`'s
  `once`). The page's id and what was typed make the stored id, so a second tap
  or a resend finds it already there, and a change is another entry. Nothing
  extra is stored. The browser's Back button can bring a sent page back with
  its old id, so each confirmation carries the id of the save it is for, the
  tab remembers them, and a page with one of those gets a new id. On the payday
  form it also empties the add boxes (`data-added`), as every button there adds
  what they hold. A refused page keeps its id. One already
  stored is answered "nothing added", unless the page's script says it was a
  second tap (`again`). A new add form needs the macro, `AddedOnce` in its
  route, and `once` passed to `_done`.
- **An edit page saves only the boxes changed on it.** It posts what it was opened
  with (`loaded`, from the route's `_…_boxes`), and `forms.merged` keeps what is
  stored now for the rest. A box two people changed differently is refused
  once, saying what it is now; saving again uses what was typed. One the save
  would drop or hide (a debt box on a line or pot no longer a debt, a date on a
  Rolling renewal) is refused until it is put back or has a place (`unusable`). A new edit
  form needs its boxes there and a label in `forms._LABELS`.
- **Moving a debt line to Money in asks first**, naming the details it deletes
  (or the category, if chosen in the same press).
  The button posts the question back (`drop`), so a detail added since is asked
  about too.
- **A pension's year growth is worked out when shown** (`calc.year_growth`), so
  correcting a valuation corrects the forecast. `WealthSnapshot.year_growth` is
  no longer written. Old documents hold it, and it is read only for a valuation
  with none before it, which is where the spreadsheet's typed figure is.
  Deleting a valuation clears it from all the others with one before them, typed
  or not: no growth is better than one left from an old mistake.
- **Input is checked in `api/forms.py`, not in the model**, so a stored document
  with an odd value still loads.
- **`calc`'s savings total includes archived pots that hold money**, so it agrees
  with "By month" and Insights. New ones can't be archived until empty.
- **Renewals and pension accounts are archived, and deleted only from there.**
  Read them through `calc.live_renewals` and `calc.live_accounts`, never the
  document's own lists, or an archived one is counted or chased. An archived
  account leaves the totals whatever it is worth, unlike a pot, and its
  valuations stay in the activity history. `archived` is True or None on both,
  as for `skips_payday`, so a release from before it fails the selfcheck once
  something is archived.
- **A save's confirmation is a cookie, not a query string.** The address
  can then never put text on a page. `main._say_once` clears it after one
  page is shown. The digest's links still point at the section roots.
- **Money wraps nowhere.** The `money` filter puts a word joiner after the
  minus so a browser won't break "-£1,234" in two; tests strip `\u2060`.
- **There is no database.** The whole document is one JSON object in a bucket, read
  whole and written whole. A Postgres server would bill ~£13/month for tens of kilobytes.

### `/mcp`

- **`/mcp` (`mcp.py`) is read-only and sends everything the document holds**,
  notes included, with the figures the pages work out (from `calc.py`, as for
  the digest, never computed in `mcp.py`). The document holds no credentials,
  and secrets, the passcode and the token are never sent. Records are sent by
  the names in `SENT`, so a new field or record type fails
  `tests/test_mcp_records.py` until it is listed there, or in that test's
  `WITHHELD`: the schema version, and the stored flags behind a line's
  category, its payday toggle and a pot's purpose, which go as the app reads
  them. Every list is paged, and no tool writes.
- **`/mcp` is POST only, with no server stream**: an open one would stop the
  service scaling to zero.
- **`/mcp` has the SDK's DNS-rebinding protection off**: it guards an
  unauthenticated server on localhost, every request here needs a token no
  browser holds, and a host list would have to track both domains.
- **`/mcp` stays behind `appkit.csrf`.** claude.ai calls it server to server
  with no `Origin` and passes; a client in a browser on another site is
  refused.

## Storage: the inversion from repo-agent

`store.py` comes from health (which adapted repo-agent's), and **the error
handling is deliberately the opposite of repo-agent's**: reads raise, writes
raise, and the only tolerated absence is an object that has never existed. An
empty document returned on a bad read would show the savings as zero and the
next save would write that back.

- **Every write carries the generation from its read.** No generation means
  create-only (`if_generation_match=0`). A lost race is `ConflictError`, and `update()` retries once against the newer
  document. Two people use the app, so this race is real.
- **A refused write may be our own.** The library retries a save whose reply was
  lost, and that retry conflicts with the save itself, so `update()` first checks
  whether what is stored is what it just wrote.
- **Accepted: a lost reply with someone else saving before the retry** isn't
  recognised. An add is stored once but the page says "nothing added", and
  deleting a renewal or an account gives a 404 though it worked. Closing it needs
  an id stored with every save. The `xfail`s in
  `tests/test_lost_reply_acceptance.py` pin it.
- **`update(change)` may call `change` twice**, so it must be pure: no I/O, and
  no `new_id()` for anything outside the document it is handed.
- **A missing bucket is not a first run.** A 404 on the object is a first run only
  if listing the bucket works; a mistyped or deleted bucket raises.
- **On Cloud Run an unset `STATE_BUCKET` raises**, rather than falling back to the
  local file, which goes with the instance. `settings.on_cloud_run()` (`K_SERVICE`
  or `CLOUD_RUN_JOB`) is how the store tells.
- **The bucket has `prevent_destroy`, versioning and a 30-day soft delete**, and
  gcp-landingzone's deny policy stops a bucket delete. Every save is a version.
- `tests/test_store.py` covers all of this against a fake `google.cloud.storage`
  client that enforces generation preconditions, plus the real library against a
  stubbed HTTP session (the conflict check rests on what the library reports and
  sends back). `tests/test_store_faults.py` drives the app's forms through
  storage faults the same way. A change to `store.py` needs a test in one of them.
- **`integrity.check` is the document's rules** (unique ids, no orphaned entry or
  snapshot, a payday run names only live entries, one run per month, a spend is
  never positive and a deposit or payday never negative). `store.save` refuses a
  change that adds one (an old one is tolerated), the deploy selfcheck runs
  appkit's round trip (will this release drop a stored value?) but not the
  rules, which a deploy can't affect, and the backup judges the copied bytes
  nightly. **A new rule should hold for the live document**, or the backup
  fails every night until it's fixed: add it with the route change that keeps
  it, and fix any stored violation first. Problems name ids, never an
  amount, a name or a note: they reach Cloud Logging.

## Shared code: appkit, and the copies that remain

[jay-withers/appkit](https://github.com/jay-withers/appkit) holds what career,
finances and health used to copy: `appkit.headers` (security headers and the
CSP nonce), `appkit.csrf` (refuses cross-site POSTs, and the login form's
`csrf_token`, checked before the passcode; tests sign in through
`login_data()`), `appkit.manifest` (`/manifest.json`, opening on `/`),
`appkit.passcode` (`api/deps.py` only names the cookie),
`appkit.googlesignin` (wired to the gate in `api/deps.py`; `tests/fake_google.py`
stands in for Google),
`appkit.secretmanager` (`settings.py` keeps `Settings` and the cached
`secret`/`optional_secret`/`storage_client` wrappers the tests clear),
`appkit.backup` and `appkit.selfcheck` (`backup.py` and `selfcheck.py` keep
what is finances'), and `appkit.mcp` (`/mcp`'s server and token gate; `mcp.py`
holds finances' tools). It is pinned by tag in `pyproject.toml`'s
`[tool.uv.sources]` (the builder image carries git). **Fix a bug in those in
appkit, with its regression test there**; Renovate then raises the tag bump
here, `uv lock` included. appkit's lines reach Cloud Logging through the same root
handler as finances' own.

The rest are still copies, each with a header naming where it came from. Fix a
bug in every copy.

- `telemetry.py`: from health. JSON on stdout when `on_cloud_run()` so Cloud
  Logging reads each line's severity, plain text otherwise, and
  [errors and page timings to Sentry](#errors-and-slow-pages-in-sentry). The logging
  is configured in `cli.main`
  and again at the bottom of `api/main.py`, because `--reload` serves from a child
  that only imports the app.
- `mailer.py`: from market-agent. security-testing's `mailer.py` is adapted
  from this one ("fix contract bugs in both").
- `scripts/check-tf-standards.sh`: shared verbatim with the Terraform repos.

The smoke test is not a copy: `make smoke` fetches `scripts/smoke-cloud-run.sh` <!-- docs-check: ignore -->
from jay-withers/workflows at the commit `cd-publish.yml` pins
`container-apps-deploy.yml` to, so change it there. `browser-check: true`
there also loads the login page in Chromium on every release and rolls back
on a console error. `/healthz` and `/readyz` come from `appkit.health`
(`api/main.py`'s `_ready` is finances' readiness read). **Cloud Run's front end
may answer some `...z` paths itself**, so `_alias_probes` serves the same two
handlers at `/health` and `/ready`, and the smoke script, the service's probes
and Terraform use those.

## Errors and slow pages in Sentry

- **A line at ERROR sends its template to Sentry**, never its arguments or an
  exception's message. So log `"save failed: %s", value`, never an f-string, which
  would send the value too.
- **Google's logs get the whole line**, so never log an amount, a name, a note or an
  exception's text that can hold one. `Document` hides the values pydantic's errors
  would quote (`hide_input_in_errors`).
- `tests/test_sentry.py` crashes every route that writes with marked values and looks
  for them in the errors and timings sent, so add a new route to its `_writes`.
- **Page timings send route templates and the host names of outside calls as they are**,
  so neither may hold anything from the document.
- **Only `serving()` and the commands in `cli.SCHEDULED` turn it on**, and only on
  Cloud Run. Don't move `telemetry.send_errors` to `create_app` or module level: the
  tests use both. A new scheduled job goes in `SCHEDULED`.
- **A crashed `/mcp` tool reaches Sentry through `mcp.server.mcpserver`**, the SDK's
  logger. The rest of `mcp` is left out, as one of its ERROR lines has a session ID in
  its text.
- **Stopping the service takes up to 9 of Cloud Run's 10 seconds**: 6 for open
  requests, then 3 for the flush that ends the lifespan (both in `telemetry.py`). A
  failing job waits up to 5 for its own.

## The sign-in gate

Google for the people on the list in `GOOGLE-SIGN-IN`, or one shared passcode
(`APP-PASSCODE`), both in Secret Manager, and an HMAC-signed cookie lasting thirty
days. The owner chose Google beside the passcode, which stays as the fallback, so
that one person can be let in or taken off without changing it for everyone. It
sets no per-person rights: the data is a household's, so everyone signed in sees
all of it. **The gate defaults on, so a missing passcode fails closed.** The
cookie key derives from the passcode unless `COOKIE_SECRET` is set, so rotating
the passcode signs everyone out, Google sessions included.

- **The Google button links to `PUBLIC_URL`, not a relative path.** The app also
  answers on its `run.app` address, where the flow's cookie would never reach
  the callback. No `PUBLIC_URL`, one that isn't an origin, or no
  `GOOGLE-SIGN-IN` means no button.
- **Checking a session may look up `GOOGLE-SIGN-IN`, which blocks**, so an
  `async` handler does it in a thread (`_http` in `api/main.py`).

`/mcp` is outside the gate, behind its own bearer token (`MCP-TOKEN`): neither
kind of session opens `/mcp`, and the token opens no page.

Every inline `<script>` needs `nonce="{{ request.state.csp_nonce }}"`, and
templates must have no `on*=` attributes (a nonce can't cover them). The
security-testing scan reports any missing header.

## Secrets and settings

Secrets resolve from the environment, then `.env`, then Secret Manager
(`secret("RESEND-API-KEY")` reads `$RESEND_API_KEY` first). That is what makes
`make run` work with no Google Cloud, and why Terraform creates secret
*containers* but **no** `google_secret_manager_secret_version`: `make secrets`
prints the `gcloud` commands to set them by hand. Access is granted per secret,
so a secret missing from `locals.tf`'s `secret_ids` reads as PermissionDenied,
which raises even for an optional one; `tests/test_makefile.py` checks the list
against what the code reads. Changing a secret needs a restart (the passcode,
`GOOGLE-SIGN-IN` and `SENTRY-DSN` are read at start-up, and values are cached).

`selfcheck.SECRETS` / `OPTIONAL_SECRETS` must list every secret the digest
reads, and `BACKUP_SECRETS` every secret the backup job reads (checked only in
the job given `BACKUP_BUCKET`, so the digest doesn't need the R2 keys).
`MCP-TOKEN` is in neither: only the service reads it, when `/mcp` is called,
so a release deploys before it is set, and `/mcp` answers 404 until it is
(503 while the secret can't be read). `GOOGLE-SIGN-IN` is in neither for the same
reason: until it is set, the sign-in page shows only the passcode. Nor is
`SENTRY-DSN`: until it is set, nothing is sent to Sentry.
`selfcheck` runs on every deploy, so **keep it free of side effects**: no
email, no writes.

## The CLI and its workloads

`finances serve|digest|backup|restore|import|show|seed|selfcheck`, one console script.

- **Terraform sets no `command`.** The Dockerfile's `ENTRYPOINT` names the
  script and `args` picks the subcommand. market-agent took a full outage in
  September 2026 from a stale `command` under `ignore_changes`.
- `import` is the one-off spreadsheet migration (`make import FILE=...`, local
  by default, `REMOTE=1` for the bucket). It has run. Its tests against the real
  spreadsheet skip because the file was removed once the import was verified;
  the rest run against a synthetic workbook `tests/test_importer.py` builds in
  the sheet's layout (plain values, at the cell addresses `reconcile()` reads).
  Don't build on it.
- `seed` writes invented sample data and refuses to run when
  `STATE_BUCKET` is set.
- **The digest tells the app's story, not its own.** Its attention list is
  `calc.attention` (Today's), its income split `calc.income_split`
  (Insights') and its money out by category `calc.outgoings_by_category`
  (In / Out's), so compute a new figure for it in `calc.py`, never in
  `digest.py`.
- **The digest logs a line on every run, including a quiet one.** Cloud Run can
  see a crashed job but not a schedule that never fired, so silence must
  never be a normal outcome. `mailer.send` never raises, for the same reason.
- **`/healthz` answers from memory; `/readyz` reaches the document.** A liveness
  probe that touched storage would turn a bucket blip into a restart loop.
  `/healthz` must keep reporting `version` from `IMAGE_TAG`: the smoke test
  checks it. The tag, trimmed, shows beside the name in the header of every
  signed-in page (the `app_version` template global and `base.html`'s
  `version` block), and nothing when it is unset or blank. Not on the sign-in
  page (`login.html` empties the block; a new public page should too). That is
  a choice about the page, not a secret, since `/healthz` reports it to anyone.

## Deploys: gcloud, not terraform apply

Terraform creates the service and jobs on dev-containers' `placeholder:latest`
(through gcp-landingzone's Artifact Registry proxy of ghcr.io, which Cloud Run
needs), never a guessed release tag. After that, `image` **and the whole `env`
map** sit under `ignore_changes` and `make deploy IMAGE_TAG=vX.Y.Z` owns them.
So a change to any value in `common_env` needs a `make deploy` to reach a
running revision, even though `terraform plan` shows no diff (`deploy` sets
`STATE_BUCKET`, on the service `PUBLIC_URL`, which Terraform can't because it may
be the service's own address, and, on the backup job, the `BACKUP_*` values from
outputs, so a new env var needs adding there too). Moving tags (`latest`, `main`) are
rejected: a rollback names the tag that was live. Each job's env carries
`CONTAINER_APP_JOB_NAME`, which is what makes the placeholder exit instead of
serving until the task times out.

On merge, `cd-tag` tags a release and calls `cd-publish` when `src/`,
`Dockerfile`, `pyproject.toml` or `uv.lock` changed (keep that list in step with
`ci-container-build.yml`'s filter and the Dockerfile's `COPY` lines).
`cd-publish` pushes the image and deploys it to dev through the shared
`container-apps-deploy.yml` with `cloud: gcp`: `make deployed-tag`, `make deploy`,
`make smoke` (the service's `/health` and `/ready`, then one `selfcheck` run of each job), and a
rollback to the recorded tag on failure, raising a `deploy-failed` issue.
Rolling back moves the image only, so **a release must not change the stored
document in a way the previous version can't read.**

## Terraform

- Google provider, gcs backend (`jaywithers-tfstate`, prefix `finances/dev`).
  The project, its APIs and the deploy identity come from gcp-landingzone, and the
  `dev` environment's `GCP_*` variables from github-repos, so this root creates no
  project IAM: a grant that needs it belongs in gcp-landingzone. Only `dev` exists.
- `terraform test` (`terraform/tests/finances.tftest.hcl`, run by `ci-terraform`'s
  `test-directories`) pins what matters: a private versioned bucket, one
  instance at most, `args` and no `command`, the crons, a grant per secret, the
  backup alert's metric, and the alert address kept sensitive.
- File layout is enforced by `scripts/check-tf-standards.sh`:
  `locals`/`variable`/`output`/`data` blocks in matching files or topic-scoped
  variants (`main.cloud-run.tf`, `variables.optional.tf`), and
  `terraform{}`/`provider{}` in `versions.tf`. Required inputs go in
  `variables.required.tf`.
- `.terraform.lock.hcl` needs hashes for linux_amd64, linux_arm64 and
  darwin_arm64, or CI's `init` rewrites it and pre-commit fails.
- **The alert address stays out of the repo** (`alert_email_address`, sensitive):
  CI reads the `TF_VAR_ALERT_EMAIL_ADDRESS` secret github-repos sets on the `dev`
  environment, and a local plan needs it exported.
- **The domain mapping is a hand step**, since only an owner of the domain can
  create one (see the README's First-time setup). Its DNS record lives in
  jay-withers/cloudflare's `app_domains`, pointing at `ghs.googlehosted.com`.
- The digest cron (`digest_cron_expression`) is UTC (the Scheduler job is given
  `Etc/UTC`). Changing it only updates the Scheduler job.
- The Azure resources, state and identity were left untouched as the rollback
  when this moved; retiring them is a later step in the plan, not this repo's job.
- `scripts/migrate-from-azure.sh` is the one-off copy of the document and secrets
  (tested against stub `az` and `gcloud` in `tests/test_migrate.py`). It never
  replaces what differs unless that name is given with `--overwrite`. Delete it,
  with its test, once the Azure side is gone.

## Testing

`make test` is pytest, flat `tests/`, one file per module. `filterwarnings =
["error"]`, with one ignore for starlette's `TestClient` import (health and
market-agent carry the same one).

- `conftest.py` clears `STATE_BUCKET`, `GCP_PROJECT`, `K_SERVICE`,
  `CLOUD_RUN_JOB`, `PUBLIC_URL`, `GOOGLE_SIGN_IN` and `SENTRY_DSN`, stubs `.env`, points
  `LOCAL_STATE_PATH` at a tmp file and clears the `settings()`/`secret()`/`storage_client()`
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
  before `_isolated`, so its `env` sets those variables empty itself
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
  workflow injects it. For a change to the bucket path, the fake storage client in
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
- Build `--platform linux/amd64` (the Makefile does). Cloud Run is amd64-only.

## CI

Every workflow is a thin caller of
[`jay-withers/workflows`](https://github.com/jay-withers/workflows), pinned by
SHA with the tag as a comment:

- `ci-pre-commit` (`pre-commit / Pre-commit`), `ci-python` (`test / Test`,
  on `mise.toml`'s Python), `ci-codeql`.
- `ci-terraform`: validate and `terraform test` (`terraform / Terraform`), then a dev plan commented
  on the PR, behind the always-reporting `terraform-plan` gate.
- `ci-container-build`: builds the image behind the `container-build` gate,
  and checks its Python is the one `mise.toml` pins, which local runs and CI
  test on (workflows v1.35.0+; `mise.toml` is in its path filter).
- `cd-tag` → `cd-publish`, as above.
- `cd-terraform`: applies dev on merge, before the release deploys. A plan that
  deletes or replaces anything opens a `terraform-pending` issue instead and
  waits for a run from the Actions tab. Never `make apply`.
- `schedule-drift`, `manual-terraform-unlock`: the estate's standard pair.

Required checks are set in github-repos, not here.

## The backup job: keep these true

`finances backup` (backup.py, main.cloud-run-job.backup.tf) runs
appkit's backup job over finances' one document.
README's Backups section covers setup and restoring.

- **Copy bytes, not the model.** `store.load_raw` returns the object exactly as
  stored. Round-tripping through `Document` would back up what *this* version
  writes, and a field it drops would be lost from every copy.
- **Never delete from the bucket here.** R2's lifecycle rules (cloudflare
  repo) are the only retention. The R2 token is Object Read & Write on that
  one bucket.
- **The owner's private key never goes near Google Cloud or CI.** The drill key is
  separate, and readable only by what can already read the object.
- The R2 keys and the drill key are in `selfcheck.BACKUP_SECRETS`, checked
  only in the job given `BACKUP_BUCKET`. Set them before the first release
  that has the job, or its selfcheck fails the smoke test and rolls back.
- **A rollback to a release from before the job** leaves the job running an
  image with no `backup` subcommand. It fails every night, and the
  missing-backup alert says so, until a release with it deploys again.

## Commit messages

Conventional Commits, enforced by commitlint. `no-commit-to-branch` blocks
direct commits to `main`.
