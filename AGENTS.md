# Working in this repository

Home Assistant custom integration for **USPS** parcel tracking.
Distributed via the Marketplace; not part of HA core. One carrier in the
[ha-parcel-integrations](https://github.com/ha-parcel-integrations) suite,
**generated from ha-carrier-template** — everything outside *Carrier-specific
notes* is suite-wide; when in doubt check the template or a sibling repo.
No DTO layer.

API mechanics — endpoints, parameters, status vocabularies — live in the
private `carrier-research/usps/api/` and are **never** copied here.

## Shared conventions — fetch when relevant

Suite-wide rules live in
[`.github/CONVENTIONS.md`](https://github.com/ha-parcel-integrations/.github/blob/main/CONVENTIONS.md)
and are **not** repeated here. Don't fetch it every session — fetch it **before**
you act in one of these areas:

| Before you … | Fetch `CONVENTIONS.md` § |
|---|---|
| touch entities, sensors, config/options flow, coordinator, diagnostics, translations | *Home Assistant developer docs* (its table points on to the canonical HA page — don't rely on memory) |
| add/rename a parcel field, a `ParcelStatus`, or a bus event; change the sort/first-refresh; touch unmapped-status logging | *Parcel contract* — exact key set, units, sort, events + suppression; `test_parcels.py::test_normalize_publishes_exactly_the_canonical_keys` guards the key set |
| change which optional field this carrier populates vs. always returns `None` | Update `const.py`'s `CAPABILITIES` in the same commit — it feeds the comparison table on the docs site, so a field that starts (or stops) coming back non-null and isn't reflected there is a wrong claim on the website, not just a stale comment. If this carrier has more than one backend (a country-specific transport, not just a config option) with genuinely different field support, `CAPABILITIES` should be a `CAPABILITIES_BY_VARIANT` dict instead — one frozenset per backend, so a field only some backends populate doesn't get silently intersected away or overclaimed for the rest |
| ship anything that rests on unconfirmed data | *Unconfirmed data* — one-shot WARNINGs for every guessed shape/code |
| consider "fixing" a lint/pattern the skill flags (poll interval, inline client, sync requests) | *Deliberate skill divergences* — likely intentional, don't re-flag |
| commit, bump, tag, release, or write release notes; add a feature without a test | *Workflow / Commits / Versioning / Testing* |

**Suite-wide tripwires, kept inline on purpose:**
- **First refresh in `__init__.py`, before `async_forward_entry_setups`** — from
  a forwarded platform HA can't catch `ConfigEntryNotReady` and half-sets-up the
  entry. Runtime-only; tests don't catch a regression.
- **Setup stale-entity sweep is scoped to `domain == "sensor"` and skips
  `non_parcel_unique_ids`** — else it deletes the refresh button / the
  summary+diagnostic sensors. Add a new non-parcel sensor's unique_id to the set.
- **Per-parcel sensors are removed by the summary sensor** via
  `entity_registry.async_remove` (self-removal races and leaves ghosts).
- **The pickup-point summaries are a pair.** A carrier that can deliver to a
  pickup point or locker exposes both `en_route_to_pickup_point` and
  `awaiting_pickup`, even before a real parcel has shown the status or flag
  (they read 0 until then; record it in `PENDING_*`). A carrier without pickup
  points exposes neither and keeps `pickup` constantly False.
  See *Parcel contract* in `CONVENTIONS.md`. Say "pickup point", not
  "ServicePoint"/"parcel shop"/"locker", for the generic concept; the
  example carrier demonstrates both canonical sensors.

## Carrier-specific notes

Each config entry is immutable to one source: API or account. Multiple entries
are supported, including one of each source. API stores the user-owned Consumer
Key/Secret and caches only its access token in memory. It follows user-entered
codes and therefore owns the parcel editor and global services.

Informed Delivery stores no password. It stores the rotating refresh token and
the current access token, discovers packages and mail from the addresses
`/userinfo` returns, and never accepts manual parcel mutation. Its five-minute
access token and fifteen-minute rotating refresh chain require a ten-minute
runtime cadence;
after a sufficiently long Home Assistant outage it must reauthenticate.
A ten-minute cadence has no room for one lost renewal, so `_async_renew` also
decides, for every caller, when to renew next. No answer: after 30 seconds, and
closer together near the end of the chain's lifetime. An error from USPS, 429
included: after four minutes or a longer numeric `Retry-After` (capped at an
hour). No caller renews before that, and a poll that hit the error waits as long.
For renewals this fixed wait is a deliberate exception to the exponential 429
backoff under "Dynamic polling". After 15 minutes without a renewal: every ten
minutes. HTTP 400: never, because only a new sign-in helps then.
Only the connection has a short timeout. The answer carries the rotated token,
so cutting that wait short can lose the chain.
Every refresh persists **both** tokens, and setup renews the chain
(`async_restore_session`) before the first poll: the stored access token is
five minutes old at best, so a restart that polls on it leaves "expired or
revoked?" to USPS's 401 body, and a normal restart then reads as a dead
session.

**Enrolment is not reported under one fixed service name.** `granted_services`
containing `RMIN` is the known marker, but an address whose Informed Delivery
dashboard shows packages came back as `ESOF`/`MYPOST` with no `RMIN` (#16), and
the vocabulary is undocumented. So `enrolled_addresses` prefers `RMIN`
addresses and, when *no* address carries it, falls back to every address with a
composable ZIP11 — logging a WARNING with the service names it accepted. Don't
turn that back into a strict allowlist: an unenrolled account simply polls
empty, while a wrong allowlist locks out an enrolled one at setup with no way
round it. The mixed case deliberately keeps the `RMIN` subset, so a dud address
never joins the poll of an account that has a good one.

**Sign-in is a browser-session handoff, not an in-HA login.** USPS put Akamai
Bot Manager in front of the interactive sign-in's credential round: a native
POST to `/authenticate` is answered with an HTML `403` (confirmed on three
installations, two countries, #12), and rounds 0/1 plus the whole OAuth leg
stay open. The gate wants a browser that runs Akamai's JS sensor; a
server-side client cannot clear it, and faking the sensor is out of scope. So
setup and reauth take the ForgeRock SSO **session cookie** the user copies
from their own signed-in browser (`config_flow._INFORMED_SCHEMA`:
`CONF_SESSION_TOKEN`). `LoginJourney.finish()` trades it — via
`/oauth2/authorize` + the code exchange, a leg that is **not** behind the gate
— for the OAuth tokens (proven end to end against a real session). The cookie
is used once and never stored; only the rotating refresh token persists, so
steady-state and reauth frequency are unchanged — reauth is just possible
again. Reauth prefills the entry's username because the entry's `unique_id` is
derived from it, so a retype would trip `unique_id_mismatch`.

The interactive `LoginJourney` engine (`account/auth.py`:
`start`/`_advance`/`answer` and all the callback handling) is **retained but
detached** — the config-flow challenge steps were removed, so it is no longer
reachable from the UI. If USPS lifts the gate, restore those steps from git.
**We may delete the dormant engine later** (noted here so a future reader
knows it is deliberately unreferenced, not dead-by-accident). Its 403 still
raises `USPSBlockedError` if the engine is ever driven, logging the response
content type (JSON = USPS's login service refusing the journey, HTML = the
edge refusing the request) but never the body, which echoes the payload.

Tripwires from reverse-engineering that live login, each found against a real
account — kept because they are what the detached engine (and any revival of
it) depends on:
- **Own connector.** `account/session.py` builds its own IPv4
  `TCPConnector`. Any HA session helper (also `async_create_clientsession`)
  shares HA's pooled connector, and USPS's edge then answers the credentials
  round with HTTP 503.
- **`NameCallback` is only the username in the round that also has a
  `PasswordCallback`.** Elsewhere it is the emailed passcode field.
- **"Answered" is tracked by callback identity**, never by a non-empty input:
  USPS pre-fills defaults (a `ConfirmationCallback`'s default button).
- **`TextOutputCallback` with `messageType` 4 is page JavaScript**, never shown
  as a prompt. The real question is a sibling message or the input's `prompt`.
- **A "try again?" `ConfirmationCallback` is a rejection** (bad password or
  passcode, HTTP 200), not a question to render.
- `ChoiceCallback` choices are the output named `choices`,
  `ConfirmationCallback`'s the one named `options`; `waitTime` is a string.

Scanned letter mail **is** implemented, on the account source only: a
`letters` sensor plus one `image` entity per scanned piece, a
`usps_letter_announced` event and its device trigger. It rides along with the
parcel poll — no separate cadence — and queries today *and* yesterday
(Eastern), unioned by `mailpieceID`, because before the morning batch posts
"no mail yet today" and "no mail today" are indistinguishable. `Platform.IMAGE`
is forwarded **only** for an Informed Delivery entry (`INFORMED_DELIVERY_PLATFORMS`):
forwarding it for API Tracking sets up a platform that can never hold an
entity, and leaks HA's image-token timer into the test suite.

**The mail payload is confirmed on one real account only** (#29, three
`MicsLetter` pieces). The other field names come from two third-party readings
that disagree in places, so `letters.py` treats everything as optional, never
raises, and warns once per session, with the response's actual keys, whenever
anything needed is missing or a mailpiece key is unknown. That logging is the
feature: it is how a wrong field name reports itself from a user's log instead
of showing an empty sensor.
- Confirmed: `imageName` sits inside the image object, and a campaign names its
  company in `brandDisplayName` (there was no `mailerName`).
- `MID` is the mailer number from the postal barcode, `serialNumber` its serial.
  A numeric `MID` is never used as the sender.
- `imagePosition` and `isReportedAsMissing` are known and stay in `raw` only.
- Still from the readings: `mailpieceID == "singleBlueBox"` is USPS's no-mail
  placeholder and is skipped; `senderName` wins over the campaign's name; the
  response's own `date` wins over the requested one; `imageName` is also read
  on the piece. **Don't drop any of these** until a real capture settles it —
  see `carrier-research/usps/api/informed-delivery.md`.

**`PseudoScan` is a USPS promotion, hidden only on request** (#23). USPS adds
digital promotions to the daily feed with `pieceType: PseudoScan`: no address,
no postage, never delivered (the reporter's screenshots show one a day next to
real `MicsLetter` scans). `CONF_HIDE_PROMOTIONS` (Informed Delivery only, off
by default) drops them after the merge, before the sensor, the image entities
and the event. Hidden ids still go into `_known_letter_ids`, so switching the
option off does not announce them. The value has been seen on one account
only, and USPS docs also mention mailer-supplied images for real flats, so
keep it opt-in until a second account confirms `PseudoScan` is never mail.

Diagnostics carry the letters list, redacted. Keys survive redaction and the
values do not, which is the whole point: a tester can paste diagnostics into a
public issue and it still settles which field names USPS really sends. That is
why the derived campaign mailer is called `campaign_mailer`, not `campaign` —
redacting a key named `campaign` would blank raw's entire campaign object and
take the field names with it.

Scan bytes are fetched server-side and served through HA's authenticated image
proxy, never as a redirect: the image URL needs the bearer token. The fetch
goes through `coordinator.async_get_letter_image`, which refreshes the
five-minute access token once on a 401 — an image can be rendered long after
the poll that discovered it.

Outgoing parcels are not supported.

Both sources deliberately return `None` for weight, dimensions and pickup
point name. API Tracking alone can expose structured history; Informed Delivery
alone can expose a delivery window: `deliveryDate` as the day, narrowed by
`text2` when it parses — `by 9:00pm` sets `planned_to`, `between 1:00pm and
3:00pm` sets both ends — and the whole day (`00:00:00`–`23:59:59`) otherwise.
Windows go through `planned_window` and are emptied by `planned_for_status`.
Package times (`eventTimestamp`, `deliveryDate`, the `text2` window) are naive
and local to the enrolled address, so they are read in Home Assistant's time
zone; only the `packages/search` request date is US Eastern.

**Pickup.** USPS can hold a parcel at a post office, so both `awaiting_pickup`
and `en_route_to_pickup_point` exist on every entry. API Tracking sets `pickup`
from `is_pickup` (the parcel reached `AT_PICKUP_POINT` in its events, sticky
after collection); it has no structured route field and never names the point,
so `pickup_point` stays `None`. Informed Delivery has no pickup status, so its
`pickup` is a constant `False`. Pending: the API's pickup wording
(`_STATUS_PREFIXES`) has not been seen on a real parcel, so both sensors read 0
until it is.

Diagnostics redact all credentials, tokens,
ZIP11 data, tracking codes and raw package identifiers.

## Options and reloads

For code-based carriers, the options flow starts with exactly `Parcels` and
`Settings` — or, where the carrier supports outgoing parcels, `Incoming
parcels` / `Outgoing parcels` / `Settings` (see the next section).
`Parcels` is one editable multi-code list; `Settings` is
a flat form — some carriers use one sectioned form
(`data_entry_flow.section`) instead; both are generator variants, not carrier
decisions. Changes apply without a restart. Two models, **do not mix them**:
- **Account-less carriers** (the default, and the `--auth byo-key` build) apply
  changes live: an update listener calls `async_request_refresh()`, so
  added/removed parcel sensors appear immediately (this is also the resume
  path after polling has fully suspended — see "Dynamic polling" below).
- **Account-based carriers** call `async_schedule_reload` on submit and register
  **no** update listener. Combining a listener with a reload-on-update flow
  is deprecated, an error in HA 2026.12+.

**`_async_options_updated` must compare `entry.options` before refreshing**
(against the snapshot on `runtime_data`). HA notifies an update listener on
*every* `async_update_entry`, not just an options edit, and the Informed
Delivery keepalive persists its rotated token pair every ten minutes — so an
unconditional `async_request_refresh()` polled USPS on the keepalive's
cadence, straight past HA's "Enable polling for updates" system option, which
only gates the coordinator's *scheduled* refresh (#14). Any new entry write
from the coordinator inherits this; don't drop the comparison.

## Auth models

Three `--auth` builds, one axis: **what the config flow asks for and
validates**, not how tracking works. `none` and `byo-key` both key tracking on
codes the user types in (`Parcels`/`Settings` options, `track_parcel` /
`untrack_parcel` services, the account-less coordinator and its full-stop /
delivered-skip behaviour below) — `byo-key` only adds a required key field
validated against the carrier's **official** API at setup, the key in
`entry.data`, and a reauth flow for when the key is rotated or revoked outside
Home Assistant (`USPSAuthError` from any per-parcel fetch raises
`ConfigEntryAuthFailed` for the whole poll — one credential covers every
tracked code, so a rejected key is never treated as one parcel's problem).
`credentials` is the only one that changes the *tracking* model too (an
account feed, not user-entered codes) — see the split above.

Reach for `byo-key` only when carrier-research has already established that
the carrier's *unauthenticated/consumer* surface is unusable (bot-walled,
requires a session a script can't hold) and that the *official* developer key
is reachable by a private individual — `key_access: consumer` in the research
doc's front matter, not `business`. A `business`-gated key is a wall, not a
BYO key, whatever the portal's own copy claims (see
`carrier-research/AGENTS.md`'s "Standing rulings").

## Incoming and outgoing parcels

**Add outgoing support whenever the carrier lets a consumer send a parcel** —
a C2C shipment, a locker drop-off, a marketplace or returns label. It is not
an optional extra to bolt on later: without it a parcel the user sent counts
towards `incoming_active` and sits on their dashboard next to the ones they
are waiting for. A carrier that genuinely has no consumer-sending surface is
exempt — say so in *Carrier-specific notes* so the gap reads as a decision.

Where the direction comes from has exactly two answers, and which one applies
follows from the carrier, not from taste:

- **Account-based** — the account feed distinguishes them, so derive it and
  never ask the user. A shipment matching neither side logs a one-shot
  warning and defaults to incoming rather than disappearing from every list.
  That is either one call split on a direction field, or a separate "sent"
  endpoint.
- **Account-less** — the payload cannot reveal it (the user's own parcel and
  a stranger's look alike, and there is no account identity to compare a
  party against), so the **user declares it per parcel**: two menu entries in
  the options flow, each the same multi-code list, plus a `direction` field on
  `track_parcel`. Store it as `CONF_DIRECTION` on the `CONF_PARCELS` dicts,
  defaulting to incoming, so entries written before the option existed need no
  migration. Re-filing a code under the other direction moves it instead of
  erroring — that is the correction path.
  **Never infer direction from free-text event wording**: a handover sentence
  that happens to name the drop-off point is not a structured field, says
  nothing before handover, and silently ties the split to one locale.

Above that split the shape is identical either way, and is suite-wide:
`coordinator.outgoing` / `coordinator.delivered_outgoing` alongside `data` /
`delivered`; `outgoing_parcels` + `outgoing_delivered_parcels` summary
sensors (their unique_ids belong in `non_parcel_unique_ids`); per-parcel
sensors spawned for **both** directions; the
`<domain>_outgoing_parcel_status_changed` / `_outgoing_parcel_delivered`
event pair, with **no** `registered` and no delivery-time event for outgoing;
`awaiting_pickup`, `next_delivery` and the calendar staying incoming-only;
and both new lists in `diagnostics.py`. The aggregator needs no change — it
buckets on the sensor suffix and the event prefix. Also set
`directions: incoming+outgoing` for the carrier in the docs site's
`data/carriers.yml`.

## Tracking-code validation

In code-based carriers (account-based sources have no code entry),
`valid_tracking_code` in `config_flow.py` accepts every non-empty code — no
format regex. This is a suite-wide convention, not a per-carrier TODO: real
tracking-number formats vary too much across carriers, and are often not
fully confirmed even for this one, to gate on a guessed shape. A too-strict
regex risks rejecting a genuinely valid code; an actually-bad code just comes
back "not found" on the next poll, which is a far cheaper failure mode. Do
not add one back in, even once the format is confirmed.

## Dynamic polling

There is no user-facing polling interval — this is a deliberate suite-wide
choice, not a gap. `coordinator.py`'s `_hottest_tier_minutes` /
`_next_update_interval` recompute `update_interval` at the end of every
refresh. The reference carrier in `ha-carrier-template` (its `coordinator.py`)
is the canonical implementation every carrier mirrors; the design rationale (quiet window, tiers, stagger,
backoff, delivered-skip) is spelled out below.

- **Quiet window:** no polling 00:00–06:00 local time, except two daily
  anchors (~00:00 and ~06:00) for overnight / end-of-day catch-up.
- **Tiers while polling:** *hot* (15 min) when a tracked, not-yet-delivered
  parcel is `out_for_delivery` within an hour of its `planned_from` (or has no
  `planned_from` at all); *mid* (45 min) for anything else still in flight —
  `problem`/`returning` included, deliberately not hot. Account-based carriers
  never fully stop even with nothing hot or in transit: the mid-tier poll is
  also how a new shipment gets discovered.
- **Full stop (account-less carriers only):** `update_interval = None` when
  nothing is tracked or every tracked parcel is delivered. Resumes the moment
  a parcel is added back, via the options-flow refresh above.
- **Stagger:** a small, stable per-install offset (hash of the config entry
  id) is added to every computed interval so installs don't all hit an anchor
  or tier boundary at the same second.
- **429 backoff:** a 429 anywhere in a poll raises `UpdateFailed` with
  `retry_after` — the carrier's own `Retry-After` header if present, otherwise
  an exponential backoff tracked per-coordinator. `api.py`'s
  `…ApiError.status_code` / `.retry_after` carry this from the HTTP layer.
- **Delivered codes are skipped from the fetch (account-less carriers only):**
  once a tracking code's payload comes back `delivered`, `coordinator.py`
  excludes it from the next cycle's fetch — its payload can never change
  again. `self._delivered_codes` (keyed on the tracking code, not the barcode)
  is rebuilt from each cycle's results and intersected with the tracked set on
  untrack. The code stays in the options list, keeps its sensor and its
  cached payload, and still shows under the retention window — it just costs
  no more requests. `coordinator.delivered_codes` surfaces the count in
  diagnostics. Account-based carriers have nothing to skip here — one account
  call already returns everything, so they either have no `delivered_codes` or
  it is always empty.

A carrier that genuinely throttles or soft-bans traffic harder than the 429
backoff handles is a documented, local divergence from this in that one
repo's own `AGENTS.md` — not a generator flag.

## Module layout

| File | Carrier-specific? |
|---|---|
| `api/` (credentialed API client, coordinator, normalizer and error types) | **yes** |
| `account/` (account auth, client, coordinator, normalizer and `letters.py`) | **yes** |
| `image.py` (letter scans; no-ops on an API Tracking entry) | no |
| `const.py` (domain, URLs, `ParcelStatus`, option keys) | partly (URLs) |
| `parcels.py` (status map, `normalize_parcel`, history, sort, filters — pure, no I/O) | partly (the status map, `normalize_parcel`) |
| `coordinator.py` (fetch, cache, event firing) | mostly not |
| `config_flow.py` | partly (code validation; key/credential validation on `--auth byo-key`/`credentials`) |
| `sensor.py` / `button.py` / `calendar.py` / `device_trigger.py` | no |
| `device.py` (shared device-info helper) | no |
| `diagnostics.py` | partly (`TO_REDACT`) |
| `services.py` (`track_parcel` / `untrack_parcel`, account-less only) | no |

`parcels.py` is deliberately free of I/O and HA objects so the per-carrier part
stays unit-testable without Home Assistant. Config: `ConfigEntry.runtime_data`
(typed, no `hass.data`), `PARALLEL_UPDATES = 0`, coordinator takes
`config_entry=entry`. `aiohttp.ClientError` is caught **per parcel** in the gather
loop (one bad parcel doesn't fail the poll) but **not** around the whole update
(the coordinator wraps that). Entities: `has_entity_name` + `translation_key`,
`icons.json`, translated units, `_attr_attribution`, `_unrecorded_attributes` on
anything with a parcel list or `raw`. Over-redact diagnostics — they get pasted
into public issues.

## Running tests

```
python -m pytest tests/ --cov=custom_components.usps
```

Coverage must stay **above 95%** (silver `test-coverage` rule). Run before
committing. A code change updates the README + this file + `docs/` in the same
commit; the API reference lives in your own private research notes, never in
this repo.
