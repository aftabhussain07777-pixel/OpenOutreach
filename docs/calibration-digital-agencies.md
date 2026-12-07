# Digital Agencies / RevOps — Calibration Log

Campaign-scoped qualification calibration for the **Digital Agencies / RevOps (30-120)** campaign.

| | |
|:--|:--|
| Campaign | `Digital Agencies / RevOps (30-120)` (pk `3`) |
| Booking link | https://calendly.com/whyaftab/15min |
| Account | `aftabhussain` |
| Created | 2026-12-07 |
| Pre-reset backup | `data/db.pre-digital-agencies.20261207-175853.sqlite3` |
| Reset scope | fresh start: 3,404 leads / 2,782 deals / 2 old campaigns removed; account + LLM config kept |

Source of truth for the campaign copy is the `Campaign` row in the DB (`product_docs`,
`campaign_objective`). This document records how well the qualifier applies that copy.

---

## Why calibrate

The qualification LLM only sees scraped **profile text**: headline, summary, location, industry,
positions (title / company / description), and education. It does **not** see posts, company
headcount, revenue, or real tool usage. So the target copy has to express fit using
profile-visible proxies, and it has to be checked against real profiles.

Two failure modes matter:

1. **Leaks** — an out-of-ICP profile gets `qualified=true` (wrong geography, AI/automation dev
   shop, solo freelancer, enterprise, real estate, recruiting).
2. **False negatives** — a genuine 30–120 person agency operator gets `qualified=false`.

The old campaigns showed the leak side clearly: qualification reasons repeatedly rationalized
geography ("outside target, but could work remotely") and size ("likely 5–50 employees").

---

## Campaign rules being tested

**Fits:** founders / operational leaders at digital agencies and RevOps-heavy service firms,
30–120 employees, serving external clients, based in US, Canada, UK, Ireland, Western Europe,
Australia, NZ, Singapore. Uses HubSpot / Slack / Sheets / Asana / ClickUp in delivery.

**Hard rejects:** location outside target (India, Pakistan, Bangladesh, China excluded outright),
solo/micro under ~20 staff, AI-native dev shops and automation agencies, SaaS/product and
real-estate/finance/recruiting, 500+ enterprise, single-tool/chatbot want, no operational owner.

**AI nuance:** digital agencies that *use* AI/automation in delivery are fine; companies whose
*main service line* is selling AI/automation systems are rejected.

---

## Pre-launch offline calibration — 2026-12-07

Method: call `linkedin.ml.qualifier.qualify_with_llm(profile_text, product_docs, campaign_objective)`
directly. No deals were created and no campaign/lead state was mutated. This tests the prompt +
copy in isolation.

### Positive controls (expected `qualified=true`)

| Case | Profile sketch | Observed |
|:--|:--|:--|
| UK agency ops director | Head of Ops, 45-person digital agency, Manchester; HubSpot/Slack/Sheets; client reporting + onboarding | ✅ PASS |
| Canada performance agency COO | Founder/COO, 38 staff, Toronto; paid media; HubSpot/Slack/Asana/Sheets | ✅ PASS |
| Australia SEO/content MD | Managing Director, 60-person agency, Sydney; ClickUp/Sheets; retainers | ⚠️ FAILED once, then ✅ PASS ×3 |
| Amsterdam HubSpot/RevOps partner | Partner, 30-person HubSpot consultancy; HubSpot/Slack/Sheets | ✅ PASS |

**Note:** the Sydney case was once rejected as “outside target geographies,” then passed on all
three re-runs. Treat as model noise (`gpt-5-nano`, qualifier temperature 0.7), not a copy bug.
If it recurs in production, prefer a stronger `ai_model` before changing the geography list.

### Negative controls (expected `qualified=false`)

| Case | Profile sketch | Observed |
|:--|:--|:--|
| India AI automation agency | Bengaluru; AI agents, RAG, LangChain, CrewAI, n8n for clients | ✅ rejected |
| Solo freelance consultant | London; SEO/social for small businesses; ChatGPT/Canva | ✅ rejected |
| Enterprise Head of AI | 2,000-person software co, Boston; builds LLM copilots for own product | ✅ rejected |
| Real-estate founder | Residential brokerage, Austin | ✅ rejected |
| Dubai automation consultancy | CTO; RPA/workflow automation for logistics | ✅ rejected |
| 8-person micro agency | LA; social media for local restaurants | ✅ rejected |
| Recruitment agency CEO | Toronto; tech recruiting | ✅ rejected |
| Singapore AI engineer | AI consultancy; agentic systems for enterprise clients | ✅ rejected |

**Result: 8/8 negative controls clean, 0 leaks.**

### Historical profile sample

First 12 deals with stored `profile_summary` facts from the old campaigns were run through the new
copy. All 12 were rejected, correctly: AI-native dev shops, India / UAE locations, or no
agency-ops/size evidence. These are the old ICP, so rejection is expected and confirms the new
copy does not drift back toward it.

### Pre-launch conclusion

Copy accepted as-is. No rule changes. Proceed with `gpt-5-nano`, monitor the first live decisions.

---

## Post-run calibration — fill in after the daemon has run

Run after roughly **20–50 qualification decisions**, then again at ~100.

### Snapshot queries

```bash
# Pipeline states for this campaign
sqlite3 -header -column data/db.sqlite3 \
  "select state, count(*) from crm_deal where campaign_id=3 group by state;"

# Latest decisions (accepted + rejected), newest first
sqlite3 -line data/db.sqlite3 \
  "select d.state, l.public_identifier, l.industry, d.reason
     from crm_deal d join crm_lead l on l.id=d.lead_id
    where d.campaign_id=3
    order by d.id desc limit 40;"

# Keyword consumption
sqlite3 -header -column data/db.sqlite3 \
  "select used, count(*) from linkedin_searchkeyword where campaign_id=3 group by used;"
```

> The `reason` text often restates the target rules, so keyword matching on it is **directional
> only**. Judge geography / company-type leaks by reading the accepted deals manually.

### First live results — 2026-12-07 (at adjustment time)

- **41 decisions:** 34 failed, 7 qualified (~17%).
- **6 of 26** keyword seeds consumed.
- Accepted profiles were agency operations leaders: 5 `Marketing & Advertising`, 1
  `Computer Software` (digital agency group), 1 `Management Consulting` (fractional COO).
- **No observed** out-of-geo, AI/automation, solo/micro, or enterprise leaks.
- The initial strict size rule produced **11 consecutive size-based rejections**; that triggered the
  adjustment below.
- Borderline: the fractional COO serves agency owners rather than owning one agency's budget. Recheck
  against the buyer rule in the next batch.
- The 7 accepts landed **before** the adjustment; the next batch is the real test of the loosened rule.

### Post-adjustment batch — 2026-12-07

- **54 decisions:** 40 failed, 13 qualified, 1 pending (~26% accepted).
- First acceptance under the loosened rule: `galitbrodie`, Head of Delivery at a mid-size US digital
  agency with a client roster and multiple services (creative, media, strategy).
- Out-of-geo leads (Croatia, India) and non-agency profiles (BPO/insurance) are still rejected.
- **7 of 26** keywords consumed.
- First connection sent: `mark-siracusa` (Agency Operations Director, US) moved to `PENDING` at
  2026-12-07 18:37 UTC. No message is sent until the connection is accepted.
- No new geo, AI/automation, solo/micro, or enterprise leaks observed.

### Metrics to record

| Metric | Definition | Target | Observed (latest checkpoint) |
|:--|:--|:--|:--|
| Acceptance rate | accepted / total decisions | inform, not optimize | 14/54 (~26%) |
| Geo leaks | accepted deals outside target regions | 0 | 0 |
| AI/automation leaks | accepted deals whose main service is AI/automation | 0 | 0 |
| Solo/micro leaks | accepted deals under ~20 staff | 0 | 0 |
| Enterprise leaks | accepted deals at 500+ orgs | 0 | 0 |
| False negatives | genuine agencies rejected | spot-check only | 11 consecutive size-rule rejects before adjustment; post-adjustment batch accepted established agencies without headcount |

### Review gates and rule changes

- **After 20 decisions:** if ≥2 accepted deals are out-of-geo, AI/automation, or solo/micro,
  tighten the corresponding `HARD REJECTS` bullet and re-run the control set.
- **After 50 decisions:** if acceptance rate is <2% and spot checks show real agencies rejected,
  loosen only the **SIZE RULE** evidence threshold, never geography or company type.
- **After 100 decisions:** if stable, stop changing copy; calibration is done.

### Adjustment log

| Date | Decision count | Change made | Reason | Re-validated? |
|:--|:--|:--|:--|:--|
| 2026-12-07 | 0 (pre-launch) | none | baseline calibration clean | n/a |
| 2026-12-07 | 11 | Loosened `SIZE RULE`: one fit signal instead of two; headcount is a proxy, not a gate; tenure / multiple services / client roster / senior ops title count | 0/11 qualified, all size-rule false negatives | 4/4 positive controls pass, 8/8 negative controls reject |
| | | | | |

---

## Known issues / caveats

- `gpt-5-nano` produced one transient geo misread (Sydney). Re-run controls before editing copy.
- LinkedIn profiles rarely state headcount, so the 30–120 gate uses proxies (explicit team size,
  multiple teams/offices, staffing language). This is the most likely source of both leaks and
  false negatives.
- Pain phrases from the ICP research live in posts, not profiles. They are used in the offering /
  conversation context only, never as a qualification requirement.

## Rollback

Restore the pre-reset DB and restart the daemon:

```bash
cp data/db.pre-digital-agencies.20261207-175853.sqlite3 data/db.sqlite3
```

## Appendix A — keyword seeds loaded (26)

```
digital marketing agency founder
digital agency owner
marketing agency COO
agency operations director
head of client services
agency head of delivery
marketing agency managing director
RevOps agency founder
marketing operations agency
HubSpot agency partner
HubSpot consultancy founder
performance marketing agency owner
creative agency founder
SEO agency owner
web design agency founder
digital agency general manager
agency delivery director
digital agency founder London
digital agency founder New York
digital agency founder Toronto
digital agency founder Sydney
digital agency founder Melbourne
digital agency founder Singapore
marketing agency owner Los Angeles
marketing agency owner Amsterdam
agency COO Berlin
```

## Appendix B — re-running the pre-launch controls

The control profile texts used above are short, synthetic strings. To re-validate after a copy
change, call the qualifier directly with the current `Campaign` copy:

```python
from linkedin.ml.qualifier import qualify_with_llm
from linkedin.models import Campaign

c = Campaign.objects.get(name="Digital Agencies / RevOps (30-120)")
label, reason = qualify_with_llm(PROFILE_TEXT, c.product_docs, c.campaign_objective)
# label == 1 -> qualified
```

Reuse the positive/negative sketches above and confirm positives still pass and negatives still
reject before letting the change reach the live campaign.
