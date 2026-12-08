# Architecture

Detailed module documentation for OpenOutreach. See `CLAUDE.md` for rules and quick reference.

## Entry Flow

`manage.py` — stock Django management entrypoint. Bare `python manage.py` (no args) defaults to `rundaemon`.

### `rundaemon` management command (`management/commands/rundaemon.py`)

Startup sequence:

1. **Configure logging** — DEBUG level, suppresses noisy third-party loggers (urllib3, httpx, pydantic_ai, openai, patchright, etc.).
2. **Ensure DB** — `migrate --no-input` + `setup_crm` (idempotent).
3. **Onboard** — checks `missing_keys()`; if incomplete: uses `--onboard <config.json>` (non-interactive), falls back to interactive wizard (TTY), or exits with clear error (no TTY).
4. **Validate** — `LLM_API_KEY`, active `LinkedInProfile`, at least one campaign.
5. **Session** — `get_or_create_session(profile)`, sets default campaign (first campaign).
6. **Newsletter** — GDPR override + `ensure_newsletter_subscription()` (marker-guarded, runs once).
7. **Run** — `run_daemon(session)`.

Docker `start` script handles only Xvfb/VNC setup, then executes either mode: `MODE=daemon` (default) → `exec python manage.py rundaemon "$@"`; `MODE=manual` → Xvfb + VNC + `manual_browser` with all its arguments forwarded (no daemon, VNC always on in manual mode) — used for signup/login/warmup validation on a VPS.

### Other management commands

- `onboard` — standalone onboarding (interactive or `--non-interactive` with `--config-file` / individual flags).
- `postclone_setup` — import-day DB neutralization when a local `data/db.sqlite3` is cloned onto a fresh instance: flushes stale `pending` tasks to `FAILED` (past-due queue would otherwise fire on daemon boot), ramps `connect_daily_limit`/`follow_up_daily_limit` (default 5/15), and staggers every deal's `next_follow_up_at` (+2–14d) and `next_check_pending_at` (+1–4d) so nudges/checks trickle in instead of bursting. `--dry-run` prints the plan; the command aborts before writing unless exactly one active `LinkedInProfile` exists (clone-not-in-place guard).
- `setup_crm` — idempotent CRM bootstrap (default Site).
- `add_seeds` — add seed LinkedIn profile URLs to a campaign.
- `manual_browser` — launch a proxy-configured browser (pinned fingerprint) for manual work over VNC — account signup, warmup browsing. No DB access, safe before onboarding. `--save-state PATH` writes Playwright `storage_state` (cookies) to disk on exit (SIGTERM/SIGINT safe) so the session can be imported into `LinkedInProfile.cookie_data` afterwards. `--load-state PATH` seeds cookies from a storage_state file into a fresh profile before navigation (seeding is skipped if the profile already holds `li_at`); the usual flow is cookie-import day — copy the file into `data/`, run `manual_browser --url https://www.linkedin.com/feed --load-state /app/data/<file>.json`, and the saved session resumes on the feed.

## Onboarding (`onboarding.py`)

`OnboardConfig` — pure dataclass with all onboarding fields. Two constructors:

- `OnboardConfig.from_json(path)` — from JSON file (cloud / non-interactive).
- `collect_from_wizard()` — interactive questionary wizard (needs TTY), only asks for `missing_keys()`.

Single write path: `apply(config)` — idempotent, creates missing Campaign, LinkedInProfile, env vars, and legal acceptance. Four components:

1. **Campaign** — name, product docs, objective, booking link, seed URLs. Creates `Campaign` with M2M user membership.
2. **LinkedInProfile** — email, password, newsletter, rate limits. Django username from email slug.
3. **LLM config** — `LLM_PROVIDER`, `LLM_API_KEY`, `AI_MODEL`, `CONVERSATION_AI_MODEL`, `LLM_API_BASE` → writes to `SiteConfig` singleton in DB.
4. **Legal notice** — per-account acceptance stored as `LinkedInProfile.legal_accepted`.

## Profile State Machine

`enums.py:ProfileState` (TextChoices) values ARE CRM stage names: QUALIFIED, READY_TO_CONNECT, PENDING, CONNECTED, COMPLETED, FAILED. Pre-Deal states: url_only (Lead row exists but `embedding` is null), enriched (has `embedding`). `Lead.disqualified=True` = permanent account-level exclusion. LLM rejections = FAILED Deals with wrong_fit outcome (campaign-scoped).

`crm/models/deal.py:Outcome` (TextChoices): converted, not_interested, wrong_fit, no_budget, has_solution, bad_timing, unresponsive, unknown. Used by `Deal.outcome`.

## Task Queue

Persistent queue backed by `Task` model. Worker loop in `daemon.py`: `seconds_until_active()` guard pauses outside the daily active-hours window (single contiguous window, no weekend skip) → pop oldest due task → set campaign on session → RUNNING → dispatch via `_HANDLERS` dict → COMPLETED/FAILED. Failures captured by `failure_diagnostics()` context manager.

Task rows are **lazy**: `payload = {"campaign_id": <id>}` only — no `public_id`, no deal reference. The handler resolves a concrete target at execution time via a single eligibility query. Slot creation is centralized in `linkedin/tasks/scheduler.py`; no other module inserts Task rows. The module is organized in three layers:

1. **Per-type planners** — `plan_connect_window`, `plan_check_pending_window`, `plan_check_messages_window`. (``plan_follow_up_window`` was removed when follow-up merged into ``check_messages``.) Each, when no PENDING task of its type exists for a campaign, computes the right slot count `n` for the next 24h and inserts `1 immediate + (n-1) Poisson-spaced` lazy rows. The leading immediate slot kills the cold-start ramp (without it the first action would sit `T/n` away on average — ~72 min for a 20/day campaign).
2. **State-transition hook** — `on_deal_state_entered(deal)`. For PENDING transitions, stamps `deal.next_check_pending_at = now + backoff_hours`. All other transitions (CONNECTED included) are no-ops.
3. **`reconcile(session)`** — Recovers stale RUNNING tasks, then iterates campaigns × planners. Daemon calls it on startup and whenever the queue has no ready task.

Per-type recompute trigger: when a type's PENDING queue is empty for a campaign, the next idle reconcile re-plans only that type's next 24h window. No global rollover, no leftover-slot reconciliation. `AuthenticationError` (401) triggers `session.reauthenticate()` then marks the task FAILED; the planner picks the type back up on the next idle cycle.

Four task types (handlers in `linkedin/tasks/`, signature: `handle_*(task, session, qualifiers)`):

1. **`handle_connect`** — Unified via `ConnectStrategy` dataclass. Regular: `find_candidate()` from `pools.py`; freemium: `find_freemium_candidate()`. Unreachable detection after `MAX_CONNECT_ATTEMPTS` (3). No self-rescheduling — the planner owns timing.
2. **`handle_check_pending`** — Eligibility query: oldest PENDING deal in the campaign with `next_check_pending_at <= now`. If none, mark task DONE. On still-PENDING outcome, double `backoff_hours` and re-stamp `next_check_pending_at`.
3. **`handle_follow_up`** — Eligibility query: oldest CONNECTED deal in the campaign with no recent outgoing message. If none, mark task DONE. Otherwise call `run_follow_up_agent()` (returns `FollowUpDecision`: `send_message`/`mark_completed`/`wait`) and execute deterministically.
4. **`handle_check_messages`** (unified — merged old `handle_follow_up`) — `CHECK_MESSAGES_SLOTS_PER_DAY` (default 8) slots per campaign per day. Calls the Voyager conversations API to scan the inbox, filters conversations by matched `Lead.urn`, and handles both: (a) **lead reply**: syncs and replies via `run_follow_up_agent()`, resets `unanswered_follow_up_count`, stamps `deal.next_follow_up_at` for next nudge; (b) **nudge due**: sends proactive follow-up via `_handle_follow_up_nudge` when `deal.next_follow_up_at` has expired. Also catches CONNECTED deals not in the inbox (orphans, zero messages) for first outreach. Inbound inquiries from non-tracked users are skipped. The separate `plan_follow_up_window`, `enqueue_follow_up`, and `handle_follow_up` are removed. Lingering `FOLLOW_UP` tasks route to `handle_check_messages`. `BACKUP_follow_up.py` at project root holds the original implementation. **Template mode:** when `Campaign.first_message_template` is set, `_handle_follow_up_nudge` sends the rendered first template, schedules the single follow-up 3 days later, then sends `follow_up_template` and closes the deal immediately as `COMPLETED / unresponsive` (no third message). Rendering lives in `linkedin/message_templates.py` (`{first_name}`, `{last_name}`, `{industry}`, `{booking_link}`; blank first name → "there"). Manual messages pause the sequence. Deals closed this way stay inbox-tracked for `REPLY_AFTER_CLOSE_DAYS` (30) so a late reply reopens them as `CONNECTED` (`set_profile_state(..., clear_outcome=True)`) and reaches the AI conversation agent; nudge paths skip non-CONNECTED deals. Campaigns without a first template keep the AI agent and the 3-nudge cap.

## Qualification ML Pipeline

GPR (sklearn, ConstantKernel \* RBF) inside Pipeline(StandardScaler, GPR) with BALD active learning:

1. **Balance-driven selection** — n_negatives > n_positives → exploit (highest P); otherwise → explore (highest BALD).
2. **LLM decision** — All decisions via LLM (`qualify_lead.j2`). GP only for candidate selection and confidence gate.
3. **READY_TO_CONNECT gate** — P(f > 0.5) above `min_ready_to_connect_prob` (0.9) promotes QUALIFIED → READY_TO_CONNECT.

384-dim FastEmbed embeddings stored directly on Lead model, per-campaign GP models at ``Campaign.model_blob` (BinaryField, joblib-dumped with `compress=3`)`. Cold start returns None until >=2 labels of both classes.

## Django Apps

Three apps in `INSTALLED_APPS`:

- **`linkedin`** — Main app: Campaign (with users M2M), LinkedInProfile, SearchKeyword, ActionLog, Task models. All automation logic.
- **`crm`** — Lead (with embedding) and Deal models (in `crm/models/lead.py` and `crm/models/deal.py`). Also defines `Outcome` enum.
- **`chat`** — `ChatMessage` model (GenericForeignKey to any object, content, owner, answer_to threading, topic).

## CRM Data Model

- **SiteConfig** (`linkedin/models.py`) — Singleton (pk=1). `llm_provider` (TextChoices: openai/anthropic/google/groq/mistral/cohere/openai_compatible), `llm_api_key`, `ai_model` (default `gpt-5-nano`), `conversation_ai_model` (default `gpt-5-mini`), `llm_api_base`. Accessed via `SiteConfig.load()`; `linkedin/llm.py:get_llm_model()` is the primary factory; `get_conversation_llm_model()` uses `conversation_ai_model` for the follow-up agent.
- **Campaign** (`linkedin/models.py`) — `name` (unique), `users` (M2M to User), `product_docs`, `campaign_objective`, `booking_link`, `first_message_template` / `follow_up_template` (per-campaign 2-touch cold-outreach copy; blank = AI agent), `is_freemium`, `action_fraction`, `seed_public_ids` (JSONField).
- **LinkedInProfile** (`linkedin/models.py`) — 1:1 with User. `self_lead` FK to Lead (nullable, set on first self-profile discovery). Credentials, rate limits (`connect_daily_limit`, `follow_up_daily_limit` — daily-only; LinkedIn's own weekly ceiling surfaces at the handler boundary via `ReachedConnectionLimit`). Methods: `can_execute`/`record_action`/`mark_exhausted`. In-memory `_exhausted` dict for daily rate limit caching.
- **SearchKeyword** (`linkedin/models.py`) — FK to Campaign. `keyword`, `used`, `used_at`. Unique on `(campaign, keyword)`.
- **ActionLog** (`linkedin/models.py`) — FK to LinkedInProfile + Campaign. `action_type` (connect/follow_up), `created_at`. Composite index on `(linkedin_profile, action_type, created_at)`.
- **Lead** (`crm/models/lead.py`) — Per LinkedIn URL (`linkedin_url` = unique). `public_identifier` (derived from URL, unique). `urn` = unique CharField (LinkedIn entity URN, cached on first scrape). `industry` = CharField (industry name from LinkedIn profile, captured at enrichment time; lazily backfilled on re-scrape via `get_profile` and `embed_from_profile`). `embedding` = 384-dim float32 BinaryField (nullable). `disqualified` = permanent exclusion. The parsed profile dict, person name, and company name are **not stored** — they live only in memory for the lifetime of a scrape dict. Callers that need them re-scrape via `lead.get_profile(session)`. `embedding_array` property for numpy access. `embed_from_profile(profile)` computes + persists the embedding from an in-hand dict (skips the scrape). `get_labeled_arrays(campaign)` classmethod returns (X, y) for GP warm start. Labels: non-FAILED state → 1, FAILED+wrong_fit → 0, other FAILED -> skipped.
- **Deal** (`crm/models/deal.py`) — Per campaign (campaign-scoped via FK). `state` = CharField (ProfileState choices). `outcome` = CharField (Outcome choices: converted/not_interested/wrong_fit/no_budget/has_solution/bad_timing/unresponsive/unknown). `reason` = qualification reason (free text). `connect_attempts` = retry count. `backoff_hours` = check_pending backoff. `next_check_pending_at` = DateTimeField (indexed) stamped by `on_deal_state_entered(PENDING)`; the `check_pending` eligibility query and `plan_check_pending_window` both read it. `profile_summary` / `chat_summary` = JSONField fact lists (lazy, mem0-style, campaign-scoped). `value` / `cost_to_deliver` = DecimalField, nullable (money on the deal — the price vector `p`); `is_referral` = BooleanField default False (the growth knob `g`). `creation_date`, `update_date`.
- **DealStateTransition** (`crm/models/deal.py`) — Append-only log of `Deal` state changes (one row per change, plus one per Deal creation with `from_state=""`). `deal` FK, `campaign` FK (denormalized for indexing), `from_state` / `to_state` / `reason` / `outcome` (CharFields), `created_at` (indexed). `DealStateTransition.record(deal, from_state, to_state, ...)` is the single writer, called by `linkedin/db/deals.py:set_profile_state` (on change), `_create_deal`, `linkedin/db/leads.py:promote_lead_to_deal`, and `linkedin/setup/seeds.py:create_seed_leads`. Source table for the funnel model (`pipeline_matrix`). See `docs/money_as_illusion_matrix.md`.
- **Task** (`linkedin/models.py`) — `task_type` (connect/check_pending/follow_up), `status` (pending/running/completed/failed), `scheduled_at`, `payload` (JSONField), `error`, `started_at`, `completed_at`. Composite index on `(status, scheduled_at)`.
- **ChatMessage** (`chat/models.py`) — GenericForeignKey to any object. `content`, `owner`, `answer_to` (self FK), `topic` (self FK), `recipients`, `to` (M2M to User).

## Key Modules

- **`daemon.py`** — Worker loop with active-hours guard (`ENABLE_ACTIVE_HOURS` flag, `seconds_until_active()`), `_build_qualifiers()`, `_CloudPromoRotator`. Calls `scheduler.reconcile()` when the queue has no ready task.
- **`diagnostics.py`** — `failure_diagnostics()` context manager, `capture_failure()` saves page HTML/screenshot/traceback to `/tmp/openoutreach-diagnostics/`.
- **`tasks/scheduler.py`** — Single owner of Task row creation. Per-type planners (`plan_connect_window` / `plan_follow_up_window` / `plan_check_pending_window`) emit lazy slots with `1 immediate + (n-1) Poisson-spaced`; `poisson_slot_times(now, n, horizon_hours)` + `working_seconds_in_window(start, end)` are the spacing primitives. State-transition hook `on_deal_state_entered` only stamps `Deal.next_check_pending_at` for PENDING. `reconcile()` recovers stale RUNNING + dispatches the per-type planners.
- **`tasks/connect.py`** — `handle_connect`, `ConnectStrategy`.
- **`tasks/check_pending.py`** — `handle_check_pending`, exponential backoff.
- **`tasks/follow_up.py`** — Shared nudge constants/helpers (`MAX_UNANSWERED_FOLLOW_UPS = 3` applies to AI mode; template mode caps at 2), rate limiting.
- **`pipeline/qualify.py`** — `run_qualification()`, `fetch_qualification_candidates()`.
- **`pipeline/search.py`** — `run_search()`, keyword management.
- **`pipeline/search_keywords.py`** — `generate_search_keywords()` via LLM.
- **`pipeline/ready_pool.py`** — GP confidence gate, `promote_to_ready()`.
- **`pipeline/pools.py`** — Composable generators: `search_source` → `qualify_source` → `ready_source`.
- **`pipeline/funnel.py`** — Pure funnel math (no Django): `transition_counts`, `outflow_counts`, `conversion_rates`, `inverse_funnel` (per-1-completion upstream load), `bottleneck_ranking` (leverage of a 10% rate gain), `weakest_link`. Chain defined in `FUNNEL_CHAIN` (Qualified → Ready to Connect → Pending → Connected → Completed). Backs the `pipeline_matrix` command.
- **`ml/qualifier.py`** — `Qualifier` protocol, `BayesianQualifier`, `KitQualifier`, `qualify_with_llm()`.
- **`ml/embeddings.py`** — FastEmbed utilities, `embed_text()`, `embed_texts()`.
- **`ml/profile_text.py`** — `build_profile_text()`.
- **`ml/hub.py`** — HuggingFace kit loader (`fetch_kit()`).
- **`browser/session.py`** — `AccountSession`: linkedin_profile, page, context, browser, playwright. `campaigns` cached_property (list, via Campaign.users M2M). `ensure_browser()` launches/recovers browser. `self_profile` cached_property (re-discovers via Voyager on first access per session — no DB cache; one extra scrape per daemon restart). Cookie expiry check via `_maybe_refresh_cookies()` (reads the live persistent-profile cookie jar). `reauthenticate()` forces fresh login (close browser, delete the persistent profile + saved cookies, re-launch).
- **`browser/registry.py`** — `get_or_create_session()`, `get_first_active_profile()`, `resolve_profile()`, `cli_parser()`/`cli_session()` (shared CLI bootstrap for `__main__` scripts).
- **`browser/login.py`** — `start_browser_session()` — browser launch + LinkedIn login. `launch_browser()` opens a Patchright **persistent Chromium context** (`launch_persistent_context`) with real Google Chrome (`channel="chrome"`), `no_viewport` (follows the window; `--start-maximized` fills the Xvfb screen — Chromium persists window geometry per profile), `BROWSER_PROFILE_DIR` (default `data/browser-profile`, env-overridable), per-instance egress proxy (`PROXY_URL`/`PROXY_BYPASS` env → `proxy=`; fail-fast: `launch_browser()` refuses a no-proxy session unless `ALLOW_DIRECT_EGRESS=1`), pinned `locale` + `timezone_id` (default `ACTIVE_TIMEZONE`). No user-agent/viewport injection (Patchright best practice). The profile is the source of truth for session state; DB `cookie_data` only seeds cookies into an empty profile via `context.add_cookies()`. Stale Chrome `SingletonLock` files are cleared before launch; `reset_browser_profile()` deletes the profile on re-auth. Aborts configured resource types via `context.route` (`BROWSER_BLOCKED_RESOURCE_TYPES`, default `image`/`media`, env-overridable comma list — empty disables the route, needed for CAPTCHA/signup sessions); DOM + Voyager XHRs unaffected. Proxy credentials are redacted in logs via `_redacted_proxy()`. `log_exit_ip()` always logs the live egress IP (so rotations can be correlated with LinkedIn challenges) by loading `api.ipify.org` in a throwaway page through the same proxied context (LinkedIn's CSP blocks in-page `fetch()` to third-party hosts); when `EXPECTED_EXIT_IP` is set it fail-fasts (RuntimeError) on mismatch or unverifiable IP.
- **`browser/nav.py`** — Navigation, auto-discovery, `goto_page()`.
- **`db/leads.py`** — Lead CRUD, `get_leads_for_qualification()`, `disqualify_lead()`, `_cache_urn_from_profile()`.
- **`db/deals.py`** — Deal/state ops, `set_profile_state()`, `increment_connect_attempts()`, `create_disqualified_deal()`.
- **`db/chat.py`** — `sync_conversation()`, `_sync_from_api()`, folds newly-synced messages into `Deal.chat_summary` via `update_chat_summary`.
- **`db/summaries.py`** — Single mem0-style LLM boundary. `materialize_profile_summary_if_missing(deal, session)` fires on first follow-up touch (one Voyager re-scrape per `(lead, campaign)` lifetime); `update_chat_summary(deal, new_messages, *, seller_name)` folds newly-synced ChatMessages incrementally via `reconcile_facts`, which routes new facts through mem0's UPDATE prompt to apply ADD/UPDATE/DELETE/NONE events (mirrors `mem0/memory/main.py::Memory._add_to_vector_store` lines 594-700, with vector-store ops replaced by an in-memory dict because `Deal.chat_summary` is a flat list). `_format_messages_for_extraction` filters to incoming messages only, so `chat_summary` holds facts about the lead and a one-sided outgoing burst is a noop. `extract_facts(text, *, seller_name, context)` runs `pydantic_ai.Agent(get_llm_model(), output_type=FactList)` against the vendored `_FACT_EXTRACTION_PROMPT` plus an unconditional identity-binding block (`_build_identity_binding`) telling the LLM that `[Me]` is `seller_name`, so seller-name greetings in `[Lead]` messages don't get misattributed to the lead. `reconcile_facts(existing, new, *, seller_name)` prepends the same binding to mem0's UPDATE prompt with an explicit "DELETE contamination" instruction — previously-stored facts that describe the seller as the lead _should_ clean up on the next sync that produces a conflicting fact, though this is best-effort (the upstream mem0 prompt is example-heavy and the cleanup hint is one prepended sentence; dormant deals stay contaminated). `seller_name_from(session)` is the single derivation point — `first_name` from `session.self_profile` with username fallback. mem0's `DEFAULT_UPDATE_MEMORY_PROMPT` and `get_update_memory_messages` live under `linkedin/vendor/mem0/configs/prompts.py` (mirrors upstream path so future syncs are a clean diff; pinned commit recorded in the file header).
- **`url_utils.py`** — `url_to_public_id()`, `public_id_to_url()` — LinkedIn URL ↔ public identifier conversion. Pure utility, no DB dependency.
- **`conf.py`** — Config constants, `CAMPAIGN_CONFIG`. LLM construction lives in `llm.py`. Also owns per-instance env config: egress proxy (`PROXY_URL`, `PROXY_BYPASS`, `EXPECTED_EXIT_IP`, `ALLOW_DIRECT_EGRESS` opt-out for the launch guard), fingerprint pinning (`BROWSER_TIMEZONE_ID`, `BROWSER_LOCALE`) and the persistent Chrome profile (`BROWSER_PROFILE_DIR`).
- **`llm.py`** — Two model factories + `run_agent_sync(coro)` sync boundary. `get_llm_model()` reads `ai_model` from `SiteConfig` and dispatches via per-provider builders (OpenAI / Anthropic / Google / Groq / Mistral / Cohere / openai_compatible) to the right `pydantic_ai.models.Model` — used by all system LLM calls (qualifier, keyword generation, summaries, etc.). `get_conversation_llm_model()` reads `conversation_ai_model` — used exclusively by the follow-up agent so a cheaper model can be assigned to chat interactions. Both builder functions accept a `model_field` kwarg to select which field to read. Call sites build `Agent(get_llm_model(), ...)` and invoke `run_agent_sync(agent.run(prompt))` — never `Agent.run_sync`, whose anyio portal leaves the caller's thread running-loop slot populated and poisons subsequent sync Playwright calls (`"using Playwright Sync API inside the asyncio loop"`). `run_agent_sync` drives the coroutine to completion on a short-lived worker thread with its own event loop; per-thread asyncio slots are independent, so the caller's thread stays clean regardless of what anyio / pytest-anyio / Jupyter / etc. did to it.
- **`exceptions.py`** — `AuthenticationError`, `TerminalStateError`, `SkipProfile`, `ReachedConnectionLimit`.
- **`onboarding.py`** — Interactive setup.
- **`agents/follow_up.py`** — Follow-up agent. Single LLM call with structured output (`FollowUpDecision`). Conversation is read in Python and injected into the prompt. No tool-calling loop. `decision.message` is sanitized post-LLM via `_strip_dashes()` — em/en dashes (`—`/`–`) the model emits despite the prompt rule are collapsed to a single space before the message is returned. Bypassed for cold outreach when the campaign defines message templates; still used for all lead replies.
- **`message_templates.py`** — Deterministic cold-outreach templates. `template_for_step(campaign, deal)` maps `unanswered_follow_up_count` 0 → `first_message_template`, 1 → `follow_up_template`, later → empty. `render_message_template()` substitutes `{first_name}` (fallback "there"), `{last_name}`, `{industry}`, `{booking_link}`; unknown placeholders are logged and left visible. `TEMPLATE_SEQUENCE_MAX_MESSAGES = 2`, `TEMPLATE_SEQUENCE_DELAY_DAYS = 3`.
- **`agents/opportunity_detector.py`** — Opportunity detector. Runs on each new lead reply in the `check_messages` lead-reply path, BEFORE the follow-up agent responds. Single LLM call with structured output (`OpportunityAssessment`). If `notify_recommended` is true OR `opportunity_score >= SiteConfig.opportunity_score_threshold` (default 0.8), it sends a Telegram notification via `notify_opportunity()` and sets `Deal.opportunity_flagged = True` — a human-takeover flag that pauses all agent auto-replies (both the lead-reply path and `_handle_follow_up_nudge` skip when set). Assessment persisted on `Deal.opportunity_assessment` (JSONField). Testable offline via `python manage.py simulate_opportunity`.
- **`actions/`** — `connect.py` (`send_connection_request`), `status.py` (`get_connection_status`), `message.py` (`send_raw_message`), `profile.py` (profile extraction), `search.py` (LinkedIn search), `conversations.py` (`get_conversation`).
- **`api/client.py`** — `PlaywrightLinkedinAPI`: browser-context fetch (runs JS `fetch()` inside Playwright page for authentic headers). `timeout_ms` constructor param (default 30s). `get_profile()` with tenacity retry.
- **`api/voyager.py`** — `LinkedInProfile` dataclass (url, urn, full_name, headline, positions, educations, country_code, supported_locales, connection_distance/degree). `parse_linkedin_voyager_response()`.
- **`api/newsletter.py`** — `subscribe_to_newsletter()` via Brevo form, `ensure_newsletter_subscription()`. No config parsing — subscribe_newsletter is a BooleanField.
- **`api/messaging/send.py`** — Send messages via Voyager messaging API.
- **`api/messaging/conversations.py`** — Fetch conversations/messages.
- **`api/messaging/utils.py`** — Shared helpers: `encode_urn()`, `check_response()`.
- **`setup/gdpr.py`** — `apply_gdpr_newsletter_override()`.
- **`setup/self_profile.py`** — `discover_self_profile()` — fetches self profile via Voyager API, sets `linkedin_profile.self_lead`.
- **`setup/seeds.py`** — User-provided seed profiles: parse URLs, create Leads + QUALIFIED Deals.
- **`management/setup_crm.py`** — Idempotent CRM bootstrap (Site creation).
- **`management/commands/industry_stats.py`** — `python manage.py industry_stats [--campaign NAME]`. Prints a table of Outreach rate by industry: Industry, Accepted%, Replied%, and Meeting count. Aggregates over Deals → Leads → ChatMessages via ContentType subquery.
- **`management/commands/pipeline_matrix.py`** — `python manage.py pipeline_matrix [--campaign NAME] [--target N]`. Prints the funnel model from `DealStateTransition` + `ActionLog`: (1) transition matrix (counts + row-rates), (2) chain conversion rates, (3) inverse funnel per N completions, (4) bottleneck ranking + weakest link, (5) cost per win (ActionLog effort, `DEFAULT_EFFORT_SECONDS` fallback) and deal value. Pure math in `pipeline/funnel.py`. Exits gracefully when no transitions exist.
- **`admin.py`** — Django Admin: SiteConfig, Campaign, LinkedInProfile, SearchKeyword, ActionLog, Task, ChatMessage.
- **`django_settings.py`** — Django settings (SQLite at `data/db.sqlite3`). Apps: crm, chat, linkedin.

## Configuration

- **`SiteConfig`** (DB singleton) — `llm_provider` (required, defaults to `openai`; choices: `openai`/`anthropic`/`google`/`groq`/`mistral`/`cohere`/`openai_compatible`), `llm_api_key` (required), `ai_model` (required, default `gpt-5-nano`), `conversation_ai_model` (required for follow-up agent, default `gpt-5-mini`), `llm_api_base` (required only for `openai_compatible`). Editable via Django Admin.
- **`conf.py` schedule** — `ENABLE_ACTIVE_HOURS` (`False`), `ACTIVE_START_HOUR` (9), `ACTIVE_END_HOUR` (19), `ACTIVE_TIMEZONE` (system-local IANA name, falls back to "UTC"). Daemon sleeps outside this window. No weekend/rest-day handling — humans use LinkedIn 7 days a week.
- **`conf.py` planner cap** — `CHECK_PENDING_DAILY_CAP` (100). Maximum `check_pending` slots planned per 24h window per campaign; overflow rolls into the next planning cycle.
- **`conf.py:CAMPAIGN_CONFIG`** — `min_ready_to_connect_prob` (0.9), `min_positive_pool_prob` (0.20), `check_pending_recheck_after_hours` (24), `qualification_n_mc_samples` (100), `enrich_min_delay_seconds` (6), `enrich_max_delay_seconds` (10), `enrich_max_per_page` (10), `burst_min_seconds` (2700), `burst_max_seconds` (3900), `break_min_seconds` (600), `break_max_seconds` (1200), `min_action_interval` (120), `embedding_model` ("BAAI/bge-small-en-v1.5").
- **Prompt templates** (at `linkedin/templates/prompts/`) — `qualify_lead.j2` (temp 0.7), `search_keywords.j2` (temp 0.9), `follow_up_agent.j2`.
- **`requirements/`** — `base.txt`, `local.txt`, `production.txt`, `crm.txt` (empty — DjangoCRM installed via `--no-deps`).

## Docker

Base image: `python:3.12-slim-bookworm` (deps + runtime stages). VNC: x11vnc on 5900 inside the container, noVNC published on `127.0.0.1:6080` (SSH tunnel access only — x11vnc runs `-nopw`). `BUILD_ENV` arg selects requirements. `local.yml` passes runtime config in via compose interpolation (`MODE`, `TZ`, `PROXY_URL`, `PROXY_BYPASS`, `EXPECTED_EXIT_IP`, `BROWSER_TIMEZONE_ID`, `BROWSER_LOCALE`, `BROWSER_BLOCKED_RESOURCE_TYPES` — unset → `image,media` default; explicitly empty → blocking disabled). Dockerfile at `compose/linkedin/Dockerfile`. Install: uv pip → DjangoCRM `--no-deps` → requirements → `patchright install --with-deps chrome`.

## CI/CD

- `tests.yml` — pytest in Docker on push to `master` and PRs.
- `deploy.yml` — Tests → build + push to `ghcr.io/eracle/openoutreach`. Tags: `latest`, `sha-<commit>`, semver.

## Dependencies

`requirements/` files. DjangoCRM's `mysqlclient` excluded via `--no-deps`. `uv pip install` for fast installs.

Core: `patchright`, `Django`, `django-crm-admin`, `pandas`, `pydantic-ai-slim` (with `openai`/`anthropic`/`google`/`groq`/`mistral`/`cohere`/`bedrock` extras), `jinja2`, `pydantic`, `jsonpath-ng`, `tendo`, `termcolor`, `tenacity`
ML: `scikit-learn`, `numpy`, `fastembed`, `joblib`
