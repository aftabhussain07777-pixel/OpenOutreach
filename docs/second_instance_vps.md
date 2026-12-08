# Deploying a Second Instance to the VPS (second LinkedIn account)

> **Goal:** run a **second LinkedIn account** as a fully isolated instance on the
> VPS, alongside the existing one in `/opt/OpenOutreach`.
>
> **Source:** you already have a second instance running **locally**; this doc
> covers pushing it to the VPS at `/opt/OpenOutreach-2`.
>
> **Campaign:** the second account **replaces** its campaign with instance 1's
> `Digital Agencies / RevOps (30-120)` — see §8.
>
> **Verdict:** feasible on this box (4 vCPU, ~6.5 GB free RAM, ~50 GB free disk;
> instance 1 idles at ~258 MB / 0.36%). The hardware is not the constraint —
> **isolation and a dedicated second IP are.**

---

## 1. Why a second *instance* (not a second profile)

`linkedin/browser/registry.py:get_first_active_profile()` returns the **first
active** `LinkedInProfile`. If you add a second active profile to the existing
database, the daemon runs whichever row sorts first — unpredictably. So the second
account **must** be its own instance: its own DB, its own Chrome profile, its own
egress proxy. This is also what you want for ban isolation.

### Isolation model

| Isolated per instance | Shared |
| --- | --- |
| `data/db.sqlite3` (separate CRM + funnel data) | Docker daemon + base image |
| `data/browser-profile` (separate fingerprint) | GitHub repo / local checkout |
| Egress proxy + exit IP | — |
| Host VNC port (`6080` vs `6081`) | — |

---

## 2. Prerequisites (only you can supply these)

1. Second **`PROXY_URL`** (+ `PROXY_BYPASS` if needed) **and its exit IP**.
   Never share instance 1's IP across two automated accounts.
2. Second account's **LinkedIn email + password** (already in your local DB if you
   copy the DB — see §4).
3. Campaign for account 2 — this doc **replaces** the target's campaign with
   instance 1's `Digital Agencies / RevOps (30-120)` config (see §8).
4. Whether to reuse the **same LLM key** or a separate one.

---

## 3. One upstream change: make the VNC port configurable

`local.yml` currently hardcodes the host port:

```yaml
    ports:
      - "127.0.0.1:6080:6080"
```

Change it to:

```yaml
    ports:
      - "127.0.0.1:${VNC_PORT:-6080}:6080"
```

Instance 1 keeps `6080` (default) and needs no restart; instance 2 sets
`VNC_PORT=6081`. Commit + push so both checkouts share the change.

---

## 4. Push your local instance to the VPS

You have two independent choices — **code** and **data**.

### 4a. Push the code

**Option A — via git (recommended, reproducible):**

```bash
# on your local machine, in the second instance's checkout
git add -A && git commit -m "Second instance: <what changed>"
git push origin <branch>

# on the VPS
git clone <origin> /opt/OpenOutreach-2
cd /opt/OpenOutreach-2 && git checkout <branch>
```

**Option B — rsync (no git, leaves the VPS checkout dirty):**

```bash
rsync -rlptzv --exclude '.git' --exclude 'data' --exclude '.venv' \
  ./openoutreach-local/ openoutreach-vps:/opt/OpenOutreach-2/
```

> Exclude `data/` in the rsync path unless you mean to carry the DB (see 4b).

### 4b. Carry the data?

| What | Recommendation |
| --- | --- |
| `data/db.sqlite3` | **Optional** — copy it to keep CRM/campaign/funnel history and skip onboarding. |
| `data/browser-profile/` | **Do NOT copy** — Chrome profiles are host/OS-specific and fingerprint-sensitive. Let a fresh profile be created on the VPS and log in there. |
| `.env` | **Do NOT copy** — instance 2 needs its own proxy/port values (see §5). |

To carry the DB: **stop the local instance first** (so the SQLite file is
consistent), then copy it:

```bash
scp ./openoutreach-local/data/db.sqlite3 openoutreach-vps:/opt/OpenOutreach-2/data/db.sqlite3
```

With the DB present, `missing_keys()` returns empty, so the daemon **skips
onboarding** — but the credentials in that DB were captured on your local machine,
so the VPS will log in with them on first browser launch. If instead you want a
clean start, skip the DB and onboard fresh on the VPS (see §7).

---

## 5. Create `/opt/OpenOutreach-2/.env`

```
COMPOSE_PROJECT_NAME=openoutreach2
VNC_PORT=6081
TZ=<same TZ as instance 1>
PROXY_URL=<2nd proxy>
PROXY_BYPASS=<if needed>
EXPECTED_EXIT_IP=<2nd proxy exit IP>
BROWSER_TIMEZONE_ID=<tz>
BROWSER_LOCALE=en-US
BROWSER_BLOCKED_RESOURCE_TYPES=image,media
```

The directory name alone gives compose project `openoutreach-2`; setting
`COMPOSE_PROJECT_NAME` explicitly makes it deterministic.

### Verify the second proxy *before* boot

```bash
curl -x <PROXY_URL> -s https://api.ipify.org   # must equal EXPECTED_EXIT_IP
```

This matters: `launch_browser()` fail-fasts (RuntimeError) when the live exit IP
≠ `EXPECTED_EXIT_IP`.

---

## 6. Build and start

```bash
cd /opt/OpenOutreach-2
docker compose -f local.yml up --build -d
docker compose -f local.yml ps
docker compose -f local.yml logs --tail=40 app
```

Expected in the logs: the proxy exit IP, `Daemon started — 1 campaigns`, and a
reconciled task queue. Watch account 2's browser over VNC via an SSH tunnel to
`localhost:6081`.

> The container entrypoint chowns `/app/data` to the runtime user, so permissions
> are handled automatically.

---

## 7. If you started clean (no DB copied) — onboard on the VPS

The daemon needs a **TTY** to onboard, which is awkward over SSH, so use the
non-interactive path. Write `/opt/OpenOutreach-2/data/onboard.json` with the
`OnboardConfig` fields:

```json
{
  "linkedin_email": "account2@example.com",
  "linkedin_password": "...",
  "campaign_name": "...",
  "product_description": "...",
  "campaign_objective": "...",
  "booking_link": "",
  "seed_urls": "",
  "llm_provider": "openai",
  "llm_api_key": "...",
  "ai_model": "gpt-5-nano",
  "conversation_ai_model": "gpt-5-mini",
  "llm_api_base": "",
  "legal_acceptance": true,
  "connect_daily_limit": 20,
  "follow_up_daily_limit": 25
}
```

Then:

```bash
cd /opt/OpenOutreach-2
docker compose -f local.yml run --rm app python manage.py migrate --no-input
docker compose -f local.yml run --rm app python manage.py onboard \
    --non-interactive --config-file /app/data/onboard.json
docker compose -f local.yml up -d
```

**Delete `onboard.json` afterwards** — it contains credentials.

---

## 8. Use this campaign on the second account (replace)

Campaigns are **not in the repo** — they are rows in each instance's
`data/db.sqlite3` (gitignored). A `git pull` never carries a campaign and never
touches the target's existing one.

A campaign runs for an account only when the account's Django user is in the
campaign's `users` M2M:

```python
# linkedin/browser/session.py
def campaigns(self):
    return list(Campaign.objects.filter(users=self.django_user))
```

...and the daemon runs **all** campaigns of the active account. This section
**replaces** the target instance's single campaign config with instance 1's, while
keeping the account binding (`users`) intact.

Source = instance 1, campaign `Digital Agencies / RevOps (30-120)`:

| Field | Value |
| --- | --- |
| `product_docs` | present (2,096 chars) |
| `campaign_objective` | present (3,642 chars) |
| `booking_link` | `https://calendly.com/whyaftab/15min` |
| `first_message_template` / `follow_up_template` | present / present |
| `seed_public_ids` | none |
| `model_blob` (GP) | present (learned) |

> If you ever want **both** campaigns instead of replacing, create a second
> `Campaign`, copy the same fields, and bind the account:
> `campaign.users.add(profile.user)`. The daemon runs both.

### 8.1 Decide two things

- **Copy the GP model?** Yes → warm start on the same ICP (recommended). No → set
  `model_blob = None` and it relearns from this account's own labels.
- **Wipe old history?** `Deal`/`Lead` rows are campaign-scoped and survive the swap.
  If the target campaign already ran with a different ICP, wipe them (§8.4) for a
  clean clone; otherwise skip.

### 8.2 Export the source campaign (instance 1)

Run on the VPS in `/opt/OpenOutreach` (writes into its `data/`, which is
bind-mounted):

```bash
cd /opt/OpenOutreach
docker compose -f local.yml exec -T app python manage.py shell -c '
import base64, json
from linkedin.models import Campaign
c = Campaign.objects.get(name="Digital Agencies / RevOps (30-120)")
json.dump({
  "name": c.name,
  "product_docs": c.product_docs,
  "campaign_objective": c.campaign_objective,
  "booking_link": c.booking_link,
  "first_message_template": c.first_message_template,
  "follow_up_template": c.follow_up_template,
  "seed_public_ids": c.seed_public_ids or [],
  "model_blob_b64": base64.b64encode(bytes(c.model_blob)).decode() if c.model_blob else None,
}, open("/app/data/campaign_export.json", "w"))
print("exported")
'
```

Both instances live on the same VPS, so hand the fixture across:

```bash
cp /opt/OpenOutreach/data/campaign_export.json /opt/OpenOutreach-2/data/campaign_export.json
```

### 8.3 Apply on instance 2 (keep `users`)

Back up the target DB first (§10), then:

```bash
cd /opt/OpenOutreach-2
docker compose -f local.yml exec -T app python manage.py shell -c '
import base64, json
from linkedin.models import Campaign
p = json.load(open("/app/data/campaign_export.json"))
c = Campaign.objects.first()
clash = Campaign.objects.filter(name=p["name"]).exclude(pk=c.pk).first()
if clash:
    raise SystemExit("name clash: campaign pk " + str(clash.pk) + " already uses this name")
c.name = p["name"]
c.product_docs = p["product_docs"]
c.campaign_objective = p["campaign_objective"]
c.booking_link = p["booking_link"]
c.first_message_template = p["first_message_template"]
c.follow_up_template = p["follow_up_template"]
c.seed_public_ids = p["seed_public_ids"]
c.model_blob = base64.b64decode(p["model_blob_b64"]) if p.get("model_blob_b64") else None
c.save()
print("users kept:", list(c.users.values_list("username", flat=True)))
'
```

Choose "relearn" by replacing the `model_blob` line with `c.model_blob = None`.

### 8.4 Optional — wipe the old campaign history

Run **before** 8.3, only if the target campaign already discovered leads/deals
under a different ICP. The target has a single campaign, so:

```bash
cd /opt/OpenOutreach-2
docker compose -f local.yml exec -T app python manage.py shell -c '
from linkedin.models import Campaign
from crm.models import Deal, Lead
c = Campaign.objects.first()
Deal.objects.filter(campaign=c).delete()
c.search_keywords.all().delete()
Lead.objects.filter(deal__isnull=True).delete()
print("history cleared")
'
```

(`Lead.objects.filter(deal__isnull=True)` is only safe while this instance has a
single campaign.)

### 8.5 Verify and restart

```bash
cd /opt/OpenOutreach-2
docker compose -f local.yml exec -T app python manage.py shell -c '
from linkedin.models import Campaign
c = Campaign.objects.first()
print(c.name, "| docs", len(c.product_docs), "| obj", len(c.campaign_objective), "| blob", bool(c.model_blob), "| users", list(c.users.values_list("username", flat=True)))
'
docker compose -f local.yml restart app
```

`session.campaigns` is cached and the qualifiers are built at startup, so the
restart is required for the swap to take effect. Delete `campaign_export.json`
when done.

---

## 9. Verify

```bash
cd /opt/OpenOutreach-2
docker compose -f local.yml ps
docker compose -f local.yml logs --tail=40 app
docker compose -f local.yml exec -T app python manage.py pipeline_matrix
```

- `ps` shows `openoutreach-2-app-1` **Up** on `127.0.0.1:6081`.
- Logs show the correct proxy exit IP and `Daemon started`.
- `pipeline_matrix` runs (empty until deals move — see §11).
- VNC: `ssh -L 6081:127.0.0.1:6081 openoutreach-vps`, then open
  `http://localhost:6081/vnc.html`.

---

## 10. Day-to-day operations (per instance)

Each instance is independent — always run compose **inside its own directory**:

```bash
# update
cd /opt/OpenOutreach-2 && git pull && docker compose -f local.yml restart app

# logs / stop
cd /opt/OpenOutreach-2 && docker compose -f local.yml logs -f app
cd /opt/OpenOutreach-2 && docker compose -f local.yml stop
```

Back up each DB before updates:

```bash
cp data/db.sqlite3 "data/db.sqlite3.bak.$(date +%Y%m%d-%H%M%S)"
```

---

## 11. Caveats

- **LinkedIn ToS:** two automated accounts violate the user agreement (see
  `LEGAL_NOTICE.md`). Distinct IPs greatly reduce correlation but do not remove
  the risk.
- **Independent:** the two instances do not share leads, campaigns, or models.
- **Funnel data starts empty** on a clean DB — the `pipeline_matrix` output fills
  as deals change state. Copying the DB preserves prior history.
- **Browser profile must be fresh on the VPS** — copying a Chrome profile across
  machines can break fingerprint/session consistency.
- **Campaigns are per-DB, not in git** — a `git pull` never changes them. Use §8 to
  replace (or add) a campaign on the second account.

---

## 12. Rollback

```bash
cd /opt/OpenOutreach-2
docker compose -f local.yml down
rm -rf /opt/OpenOutreach-2        # removes the instance's DB + profile too
```

Instance 1 (`/opt/OpenOutreach`, port 6080) is untouched throughout.