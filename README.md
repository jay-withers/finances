# finances

Household finance tracker: savings pots, recurring commitments, debt tracking,
renewal dates and wealth. A small private web app on Google Cloud Run, replacing the
spreadsheet it was migrated from.

It exists to make the recurring jobs quicker and harder to forget:

- **Payday** — top up every savings pot in one click, then work through the
  transfer checklist. Each source of money in is switched on or off for
  payday (remembered month to month); the last step without an amount is
  what is left: the money switched on less every transfer with an amount. The
  pots' step is the total of this month's top-ups, so changing one changes both.
  Reopening a month already recorded shows what was recorded, so one pot can be
  corrected without touching the rest.
  A payday not recorded by the end of its month is still asked for until the
  next one, on the 28th. The page opens on the missed month and records it as
  that month's whatever day it is done, or this month's can be opened instead.
  A date that belongs to another month is asked about, naming both, before
  anything is recorded.
  A recorded payday can be removed: what it put in the pots comes back out,
  nothing else changes, and the month can be recorded again. The page's Earlier
  payday tile opens the one before.
- **Transfers between pots** — move money from one pot to another on the pot's
  page. Each ledger names the other pot, deleting either side removes both, and
  it counts as neither spending nor saving. An entry dated ahead is in no
  balance until its day: it is shown beside it, as "£500 still to come,
  £3,000 still to go out".
  A transfer can't use money already booked to leave later.
- **Debt** — see every debt in one place: the Debt & credit money-out lines
  and the pots counted as debt, each linked to where it is edited. The
  monthly figure is the Debt part of Insights, so every pound in it has a
  row. A debt can have a total and an end date, which give what is left and
  what has been paid (monthly payments) or saved (a debt pot). On a debt line
  "Left now" overrides that: it reduces by the monthly amount on each later
  payment day (the end date's day, else the day it was typed) until emptied.
  The box shows today's figure, and typing another restarts from today;
  changing the line later keeps the payments already made. A debt line can be
  linked to a debt pot that saves to clear it at the end: the two show
  as one, and Today warns as the end nears if the pot is short; with Left now,
  the pot's target is what will still be owed on the end date. Tick a debt
  Paid off once it is cleared: its monthly payment, and its pot's top-up, stop
  counting until it is unticked, whatever else changes on the line. Today asks about one past its end date.
- **Renewals** — see what is coming up for renewal without opening anything.
  Debts and their end dates are tracked under Debt, not here. A renewal can be
  linked to the money-out line that pays for it: each then shows the other, and
  Today and the email say what a due one costs a month. One that is finished with
  is archived, not deleted: it stops being counted or chased, and can be restored.
- **Wealth** — record a valuation each quarter, and be told when the figures
  have gone stale. An archived account keeps its valuations but leaves the totals.

A form that is half-filled or holds an unlikely value is refused, with the reason
beside it and what was typed kept. One sent twice, by a second tap or a
resend on a slow connection, is stored once, and the page says so when nothing
was added. An edit page left open saves only what was changed on it, and asks
first if someone else has changed the same box since. Deletes take a second tap, and a pot has to be
empty before it can be archived. A renewal or pension account can be deleted for
good only once it is archived.

The home screen is a tile for each area, each saying whether it needs
opening; every other page links back to it or to its section. Areas with
several jobs open on tiles too, in the same style: a pot offers Record,
Transfer, Ledger and Edit pot; Savings a tile per pot, By month, Add a pot
and Archived; In / Out Money in, Money out and Add a line; Insights Where it
goes, Savings balance and Pot trends; Pensions a tile per account, and each
account New valuation, History and Edit account; Renewals Add a renewal.
Pensions and Renewals also have Archived once something is.
Every save returns with a short confirmation, kept in a one-minute cookie
(never read from the address). A page opened from another (Today, Debt,
Renewals, Insights) returns there: `?from=` takes only a fixed list of
origins. A renewal needs a date unless it is Rolling. **Today** lists what needs attention right now. **Insights** opens
on where the monthly income goes, split into the same categories as Money
out plus "Spends & left over", then charts the last twelve months of the
savings balance and how each pot is heading. Each part opens what makes it up.

**In / Out** groups Money out by category (Housing, Utilities, Insurance,
Transport, Phone & internet, Subscriptions & TV, Groceries, Health & fitness,
Children, Pets, Debt & credit, Savings & overpayments, Other), each heading
with what it costs a month. A category is picked on the line; until one is,
the line's name decides ("Council Tax" is Housing, "Pet Insurance" is
Insurance), and a line the name says nothing about is Other, or Debt & credit
or Savings & overpayments if it was marked as one before categories.

A pot is still marked as bills, savings, spends or debt, since a pot has no
category. In where the income goes, a savings pot's monthly top-up counts as
Savings & overpayments, a debt pot's as Debt & credit, a spends pot's as
Spends & left over, and a bills pot's goes where its name says (a "Car tax"
pot is Transport), else Other. Spends & left over also takes the payday
transfers besides the pots and whatever is left over, so the parts always
add up to the income. Insights' bar colours Housing, Savings, Spends and
Debt and folds the rest into one grey "Everything else"; the list under it
names every part.

A scheduled job emails every Sunday evening: Today's list, the last week's
movements, this month's totals, the same "where the income goes" split by
category as Insights, each part with the largest thing in it, and the same money out by
category as In / Out, each heading with its lines.

## Running it locally

No Google Cloud, no credentials, no spreadsheet:

```bash
make install                        # hooks and the Python environment
make import FILE=Finances_3.xlsx    # or: make seed, for invented sample data
make run                            # http://localhost:8000 (PORT=8001 for another), passcode "local"
```

With `STATE_BUCKET` unset the document is a local `.finances.json` and
secrets come from the environment, so nothing reaches or needs Google Cloud.
On Cloud Run an unset `STATE_BUCKET` is an error, never a local file. `make
import` defaults to the local file — pass `REMOTE=1` to import into the
deployed bucket instead.
`.env.example` lists the settings a local run reads; copy it to `.env` to
change any of them. The sign-in page shows only the passcode until `PUBLIC_URL`
and `GOOGLE_SIGN_IN` are filled in there.

```
make                # every target, with a description
make test           # the suite
make typecheck      # mypy; CI runs it too
make e2e            # installs Chromium, then the browser tests in tests/e2e/
make lint           # every pre-commit hook against every file
make digest         # print the reminder email without sending it
```

Against the deployed app (`gcloud auth login`, and
`gcloud auth application-default login` for the ones that run the CLI here):

```
make url            # the app's URL (the custom domain once set)
make show           # print the deployed document as JSON
make logs           # tail the service's logs
make secrets        # print the gcloud commands that populate the secrets
make validate       # terraform validate, no credentials; plan/apply/fmt/init as usual
```

## How it is put together

Python 3.15, FastAPI and Jinja2, server-rendered. One image, one process, no
build step and no JavaScript framework — the same shape as
[health][health], and for the same reason: there is nothing here a single
rendered page cannot do.

**There is no database.** The whole document is one JSON object in a Cloud Storage
bucket,
read whole on each request and written whole on each change. A payday run adds
nine ledger entries and a renewal adds a row; a year is measured in tens of
kilobytes, and there is no query to serve. A PostgreSQL server would
bill about £13/month whether or not anything used it.

**Money is integer pence, everywhere.** A budget is a long chain of additions
that has to reconcile to the penny, and the spreadsheet's own total cell reads
`2722.5299999999997` because Excel summed 38 floats. `money.py` is the only
place a decimal string becomes a number.

**Nothing derived is stored.** Pot balances, monthly totals and the attention
list are all computed in `calc.py`. That is a direct response to how the
spreadsheet failed: it kept the pot contributions in two places, and by
migration time they had drifted £28 apart.

### Where things live

| | |
|---|---|
| `src/finances/model.py` | The document — everything, as held in the bucket |
| `src/finances/calc.py` | Balances, totals, what needs attention, and the insights figures (the email's too) |
| `src/finances/charts.py` | The insights charts' geometry, drawn as inline SVG |
| `src/finances/money.py` | Pence in, formatted strings out |
| `src/finances/store.py` | Bucket load/save, with a generation precondition |
| `src/finances/importer.py` | The one-off spreadsheet migration |
| `src/finances/digest.py` | The weekly reminder email |
| `src/finances/mailer.py` | Sending it, through Resend |
| `src/finances/backup.py` | The daily encrypted backup to R2 |
| `src/finances/restore.py` | `finances restore`: a downloaded backup into the local document |
| `src/finances/selfcheck.py` | The post-deploy check each job runs |
| `src/finances/cli.py` | `finances serve`, `digest`, `backup`, `restore`, `import`, `show`, `seed`, `selfcheck` |
| `src/finances/mcp.py` | The read-only tools behind `/mcp`, for Claude |
| `src/finances/api/` | Routes, the sign-in gate, the app |
| `terraform/` | The infrastructure — see [its README](terraform/README.md) |

### Getting in

Google, for the people on a short list, or a single shared passcode, held in
Secret Manager as `APP-PASSCODE`. Either gives an HMAC-signed session cookie
lasting thirty days. Logging out only clears that browser's cookie, so a copy of
it still works. To end a copy, change `APP-PASSCODE`, which signs everyone out,
or for a Google session take the person off the list, then restart the service.
Google lets one person be taken off without a new passcode for everyone. It adds
no boundary inside the app: the data is a household's, so everyone signed in sees
all of it. It is the app's own sign-in, not Cloud Run's, which would leave no way
in without a Google account.
[Signing in](#signing-in) says how to set it up.

The gate defaults **on**, so a missing passcode fails closed. `/mcp` has a token
of its own instead (see [below](#asking-claude-about-your-finances)).

## Signing in

The passcode always works. **Sign in with Google** appears above it once it is
set up, and lets in only the email addresses you list.

One Google OAuth client, in the project `jaywithers-platform`, serves every app.
It stays in **Testing** on purpose, as publishing it needs a privacy policy. So
everyone allowed in must be in two places: Google's list of test users and this
app's `allowed_emails`.

To set it up:

1. Open the [Google Auth Platform](https://console.cloud.google.com/auth/overview?project=jaywithers-platform)
   and check the project is `jaywithers-platform`.
2. Under **Clients**, open the client that is there and add exactly this
   authorised redirect URI:

   ```text
   https://finances.jaywithers.uk/login/google/callback
   ```

3. Under **Audience > Test users**, add the address of everyone to let in.
4. Take the line saved in your password manager when the client was made, and
   change `allowed_emails` to who may open this app. Save it as this app's, on
   one line:

   ```json
   {"client_id": "...", "client_secret": "...", "allowed_emails": ["...", "..."]}
   ```

5. Run `make secrets`, then the `GOOGLE-SIGN-IN` command it prints. The command
   waits without saying anything: paste the line, press Enter, then Ctrl-D.
6. Check it was stored whole. This prints how many people are allowed, and never
   the line itself:

   ```bash
   gcloud secrets versions access latest --secret GOOGLE-SIGN-IN --project jaywithers-finances-dev \
     | python3 -c 'import json, sys; line = json.load(sys.stdin); line["client_id"], line["client_secret"]; print("OK, people allowed:", len(line["allowed_emails"]))'
   ```

7. Start a new revision, so the service reads it:

   ```bash
   gcloud run services update finances --region europe-west1 \
     --project jaywithers-finances-dev --update-env-vars "GOOGLE_SIGN_IN_CHANGED=$(date +%s)"
   ```

8. Open <https://finances.jaywithers.uk/login>, choose **Sign in with Google**, and
   check you land on the home page.

List Gmail or Google Workspace addresses: for any other, Google can't promise
that the account is still its owner's.

**To add someone**, do step 3, add them to `allowed_emails` in the saved line,
then repeat steps 5 to 7.

**To remove someone**, take them out of `allowed_emails` and repeat steps 5 to 7:
step 7 signs them out. If they know the passcode they can still use it, so change
`APP-PASSCODE` too, before step 7, which then signs everyone out. Take them out of
the test users as well, unless they use another app.

Either way, then destroy the previous versions, which are billed until you do.

**To turn it off**, destroy every `GOOGLE-SIGN-IN` version and repeat step 7. The
button goes, and everyone who used it is signed out.

If the button is missing, look for a `GOOGLE-SIGN-IN` warning in the service's
logs: the app writes one when the line is malformed or can't be read. If Google
itself says access is blocked, the address isn't a test user, or the redirect URI
in step 2 doesn't match.

## Asking Claude about your finances

`/mcp` is a read-only [MCP](https://modelcontextprotocol.io) server, so a Claude
app can answer "how much is left on the car loan?" or "what came out of Holidays
this year?" from the document. It is off until you give it a token.

| Tool | Returns |
|---|---|
| `finances_summary` | What needs attention, this month's payday, the month's totals, savings, debt, the next renewal, pensions, and the money moved in the last N days (7 unless asked, up to 31) |
| `money_in_and_out` | Every line of money in and money out, inactive ones too, money out by category, and the month's totals |
| `where_the_income_goes` | Insights' split of the income: each part, its share and what makes it up |
| `payday` | The transfer steps and what each moves, what is left, and every payday recorded with what it put in each pot |
| `savings_pots` | Every pot with its balance, and how each has done over the last year |
| `pot_entries` | The pots' ledgers, newest first: all of them, one pot's, one kind, or between two dates |
| `savings_by_month` | Every pot together, month by month: saved, spent, imported, corrected, moved and the balance at the month's end |
| `debts` | Each debt line and debt pot, with what is owed, left and paid, and the Debt page's totals |
| `renewals` | Everything tracked for renewal, soonest first and archived ones last, with the days to go and the line that pays for it |
| `pensions` | Each account's latest figures and retirement estimate, archived ones last and out of the totals, and every valuation, optionally between two dates |

**Everything the document holds is readable**, notes included, and what a tool
returns goes to Claude. The document holds no credentials, and secrets, the
passcode and this token are never sent. A few stored fields go as the app reads
them: a money-out line's category (and whether its name chose it) rather than
the purpose flags behind it, a pot's purpose rather than its flags, and whether
a line of money in funds payday. Amounts are whole pence. Long lists come a page
at a time, and a cut answer says how to get the rest.

To set it up:

1. Make a long random token (`openssl rand -hex 32`) and keep it in your
   password manager.
2. Store it with the `MCP-TOKEN` command `make secrets` prints.
3. Start a new revision, so the service reads it:

   ```bash
   gcloud run services update finances --region europe-west1 \
     --project jaywithers-finances-dev --update-env-vars "MCP_TOKEN_CHANGED=$(date +%s)"
   ```
4. In claude.ai, add a custom connector with the URL
   `https://finances.jaywithers.uk/mcp` and the token as its API key, which
   claude.ai sends as `Authorization: Bearer <token>`.

The token opens `/mcp` only, never the pages, and neither the passcode nor
Google sign-in opens `/mcp`. Without the right token it answers 401; with none
set up, 404; and 503 when the secret can't be read.

**The service keeps what it read** until its instance stops, the finding that
there was no token included, which is why step 3 doesn't wait for it to scale to
zero.

To change the token, store a new one as in step 2, disable or destroy the
previous version (only a destroyed one stops being billed), repeat step 3, then
remove the connector in claude.ai and add it again with the new key. To turn
`/mcp` off, disable every `MCP-TOKEN` version and repeat step 3: it then answers
503.

## Errors and slow pages in Sentry

The service and the two scheduled jobs send their own errors to
[Sentry](https://sentry.io) (EU), as the service `finances`, and the service sends how
long its pages took. Google's logs are unchanged, and nothing here depends on Sentry: without its address (the DSN), or when
it is down, the app and the jobs work as before. A page that fails
waits up to 2 seconds for its report to go.

- **Sent:** each crashed page, `/mcp` tool or job, and each line logged at ERROR, with
  the version, environment, job (`digest` or `backup`), logger, the line's fixed text,
  a page's method and route (`/pots/{pot_id}`, never the address asked for), and the
  exception's type and where in the code it happened. Each process sends at most 20 an
  hour, 10 of them from one log line and 5 with one cause.
- **Each page's timing:** its method, route, status and how long it took, and the same for
  each outside call it waited on, by host name only. Not health checks, icons or the
  sign-in callback. Each process sends at most 1,500 pages and calls an hour.
- **Not sent:** amounts, names, notes or anything else the document holds or anyone
  types, the values put into a log line, exception messages, query strings, headers,
  bodies, cookies, IP addresses, who signed in, and warnings.
- **Sends nothing:** anything off Cloud Run (`make run`, tests, sample data), and every
  other command, `selfcheck` included. A digest email Resend refuses is a warning, so it
  is only in Google's logs.

To set it up:

1. In Sentry, open the project's **Settings**, then **Client Keys (DSN)**, and copy the
   DSN. This repo is public, so never put it in a file here.
2. Store it with the `SENTRY-DSN` command `make secrets` prints. The jobs read it on
   their next run.
3. Start a new revision, as the service reads it only when it starts:

   ```bash
   gcloud run services update finances --region europe-west1 \
     --project jaywithers-finances-dev --update-env-vars "SENTRY_DSN_CHANGED=$(date +%s)"
   ```

4. Look in the service's logs for a `Sentry is off` warning, which means the DSN
   couldn't be read or is malformed. With none stored, or one Sentry itself refuses, the
   app says nothing.

To turn it off, disable every `SENTRY-DSN` version and repeat step 3. The service and
jobs then log one `Sentry is off` warning each time they start.

## Deploying

**Releases deploy themselves**, except one with a major dependency update, or
while Terraform is waiting to be applied or failed: those open a
`deploy-pending` issue and wait for `cd-publish` to be run with the tag. When a
merge publishes a new image,
`cd-publish`'s `deploy` job runs this same `make deploy IMAGE_TAG=<release>`
against dev, through the shared `container-apps-deploy.yml` with `cloud: gcp` (OIDC in the
`dev` GitHub environment, exchanged for Google credentials by workload identity
federation). To redeploy an existing tag — after a failed deploy, or an
apply that recreated a workload — run `cd-publish` from the Actions tab with
that tag. Running `make deploy` by hand is for anything else, such as a
rollback.

**Every deploy is smoke-tested, and a failed one rolls back.** Before deploying,
the workflow records `make deployed-tag` (the tag on the service now). After it,
`make smoke` (jay-withers/workflows' `scripts/smoke-cloud-run.sh`, fetched at the <!-- docs-check: ignore -->
commit cd-publish pins) checks that the service and every job are configured
with the new tag, that the service's `/health` reports it as `version` on its
`run.app` address (allowing five minutes for a cold start), and that `/ready`
answers 200. The probes lack the `z` because Cloud Run's front end reserves some
such paths; `/healthz` and `/readyz` still answer too.
It then starts one run of each job with its args swapped for `finances selfcheck`,
which checks the settings, secrets and storage a real run needs and does
nothing else, and waits for each to succeed.
If the deploy or the smoke test fails, the workflow redeploys the recorded tag,
smoke-tests that, and fails the run, so a `deploy-failed` issue says whether
dev is back on the old version. Rolling back moves the image only: a release
must not change stored data in a way the previous version can't read.

```bash
make deploy IMAGE_TAG=v0.2.0
```

Images are published to `ghcr.io/jay-withers/finances/finances` by
`cd-publish` (called by `cd-tag`) on every merge that touches the application, tagged with both the release version and
the commit SHA and never with a moving tag, matching [health][health] and
[market-agent][ma].

The app is served at `finances.jaywithers.uk`, a Cloud Run domain mapping with a
Google-managed certificate. The mapping is made by hand (see
[First-time setup](#first-time-setup)), and `custom_domain_name` in
`environments/dev.tfvars` is the address `make url` prints (the digest email
carries no links, since its job is passed no `--url`, as on Azure). Its CNAME to
`ghs.googlehosted.com` is the `finances` entry in
[jay-withers/cloudflare](https://github.com/jay-withers/cloudflare), DNS only.
`make url` prints the address in use. See [terraform/README.md](terraform/README.md)
for what Terraform creates.

## First-time setup

Ordering-sensitive, and the reason `make deploy` waits until the end:

1. gcp-landingzone's bootstrap and foundation, and this repo's `gcp` block in
   [jay-withers/github-repos](https://github.com/jay-withers/github-repos),
   which puts `GCP_WORKLOAD_IDENTITY_PROVIDER` and `GCP_SERVICE_ACCOUNT` on the
   `dev` environment.
2. Run `cd-terraform` from the Actions tab.
3. Copy the data and secrets from Azure first, once, with edits frozen (see
   [below](#moving-the-data-from-azure)). Then run `make secrets` and set only
   the names the script reported missing: a freshly generated
   `BACKUP-AGE-DRILL-KEY` would make the script stop part-way. On a brand-new
   install with nothing to move, `make secrets` prints all nine: `APP-PASSCODE`,
   `RESEND-API-KEY`, `DIGEST-EMAIL-TO`, `R2-ACCESS-KEY-ID`, `R2-SECRET-ACCESS-KEY`
   and `BACKUP-AGE-DRILL-KEY` (see [Backups](#backups)), and three that can wait:
   `MCP-TOKEN`, until you want Claude to read the app (see
   [Asking Claude](#asking-claude-about-your-finances)), `GOOGLE-SIGN-IN`, until
   you want to sign in with Google (see [Signing in](#signing-in)), and `SENTRY-DSN`,
   until you want its errors and page timings in [Sentry](#errors-and-slow-pages-in-sentry).
4. **The GHCR package must be public**: there is no pull secret.
5. The document must be in the bucket **before the first `cd-publish`**, or the
   first save starts an empty one.
6. Run `cd-publish` with a release tag. Until then the service serves the
   placeholder and the jobs do nothing.
7. Create the domain mapping once, signed into `gcloud` as an owner of
   `jaywithers.uk` in Search Console. Terraform doesn't manage it, because the
   pipeline identity isn't an owner.

   ```bash
   gcloud beta run domain-mappings create --service=finances --domain=finances.jaywithers.uk \
     --region=europe-west1 --project=jaywithers-finances-dev
   ```
8. Point the `finances` DNS record at `ghs.googlehosted.com`. TLS errors for up
   to an hour are expected while Google issues the certificate.

### Moving the data from Azure

`scripts/migrate-from-azure.sh` copies `finances.json` and the secrets from the
Azure Key Vault and storage account in `rg-finances-dev` to the bucket and
Secret Manager here (`az login` and `gcloud auth login` first). Select the OLD subscription first
(`az account set --subscription <old one>`), because `rg-finances-dev` also
exists in the new one; the script prints the subscription name it is reading
from before it copies anything. Stop editing in
the old app, run it before the first release deploys, and compare what the new
app shows with the old. It never replaces something that differs unless that one
name is given with `--overwrite`, so re-running it is safe, and values are piped
through shell variables, never to disk or a command line. A secret missing from
the vault is named at the end, to be set by hand.

Once the new app is checked, **stop the old Azure jobs**, keeping the data and
the old app as the rollback:

```bash
az containerapp job delete --yes --resource-group rg-finances-dev --name caj-finances-dev-digest
az containerapp job delete --yes --resource-group rg-finances-dev --name caj-finances-dev-backup
```

They are scheduled, so only deleting them stops the schedule. Both backups write
to the same R2 `daily/` and `monthly/` keys, so a stale Azure copy could take the
month's slot, and two digests would be emailed.

The session cookie is unchanged (`finances_session`), but the cookie key
derives from the passcode, which is copied as it is, so sessions survive.

## CI/CD

Every workflow calls a shared one in
[jay-withers/workflows](https://github.com/jay-withers/workflows), pinned by
SHA.

- **ci-pre-commit**, **ci-python** (pytest, mypy, ruff and
  90% coverage floors),
  **ci-container-build** (build plus Trivy) and **ci-terraform** (validate,
  then a real plan of dev commented on the PR) on pull requests.
  **ci-codeql** scans the workflows.
- **cd-tag** → **cd-publish**: a release on every merge, published and
  deployed as above.
- **cd-terraform**: applies dev on merge, before the release deploys. A plan
  that deletes or replaces anything applies nothing: it opens a
  `terraform-pending` issue, and **Actions → cd-terraform → Run workflow**
  applies it.
- **schedule-drift**: a nightly plan of dev, writes a job summary and a
  warning (no event reaches the dashboards from Google Cloud). **manual-terraform-unlock** releases a stuck state lock.

## Backups

The document is one object in one regional bucket. Versioning, soft delete and
gcp-landingzone's deny policy on deleting buckets cover a bad write or a slip of
the hand, but not losing the project. So the **backup job** (`finances backup`, 02:45 UTC daily)
copies `finances.json` to the cloudflare repo's R2 bucket `jw-app-backups`,
encrypted with [age](https://age-encryption.org). It works the same way as
health's:

- `daily/finances/<UTC timestamp>/finances.json.age`, kept 30 days.
- `monthly/finances/<yyyy-mm>/finances.json.age`, written by the first
  successful run in the month, kept a year.

Nothing is overwritten: a rerun adds a copy beside the earlier ones.

Each copy is encrypted to two keys. One is **the owner's**, whose public half
is `backup_age_recipient` in `environments/dev.tfvars` (the same key as
health's) and whose private half lives only in a password manager. The other
is a **drill key** in Secret Manager (`BACKUP-AGE-DRILL-KEY`). After every upload
the job downloads the copy, decrypts it with the drill key, checks it matches
byte for byte and parses it as a `Document`. Any failure fails the job, which gcp-observability shows, and
the missing-backup alert emails once 25 hours pass without a verified copy. It
also emails soon after the first apply, until the first backup has run.

**Setup (once):** put the R2 token's two halves (an Account API token with
**Object Read & Write** on `jw-app-backups` only; health's works) in Secret
Manager as `R2-ACCESS-KEY-ID` and `R2-SECRET-ACCESS-KEY`, and generate the drill
key straight into Secret Manager. `make secrets` prints all three commands. Do it
**before** a release with the backup job deploys: the job's selfcheck checks
them, so a missing one fails the smoke test and rolls the release back.

**Restoring.** Download the newest `finances.json.age` from `daily/finances/<UTC timestamp>/` in the R2 bucket
`jw-app-backups` (Cloudflare dashboard). In a checkout of this repo that has had `make install`,
run this and paste the key from your password manager when asked:

```bash
make restore-local FILE=~/Downloads/finances.json.age
make run
```

`FORCE=1` replaces a local document that's already there. It checks the file first and writes
nothing if it's bad, and the key is never saved or shown. This needs no cloud. What you
change then stays on the laptop.

To put it back, first check the live document (`make show`) for anything newer than the
backup, as copying replaces the whole document. Then copy the file the restore named
(`.finances.json` unless `LOCAL_STATE_PATH` says otherwise) into that bucket, or into a new one
after a rebuild, and delete it: it is your real figures, unencrypted.

```bash
gcloud storage cp .finances.json gs://jaywithers-finances-dev-state/finances.json
```

[health]: https://github.com/jay-withers/health
[ma]: https://github.com/jay-withers/market-agent
