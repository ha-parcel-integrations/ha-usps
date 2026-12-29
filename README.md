# USPS Parcel Tracker

<!-- ha-marketplace:exclude-start -->
[![Release](https://img.shields.io/github/v/release/ha-parcel-integrations/ha-usps.svg)](https://github.com/ha-parcel-integrations/ha-usps/releases)
[![Downloads](https://img.shields.io/github/downloads/ha-parcel-integrations/ha-usps/total.svg)](https://github.com/ha-parcel-integrations/ha-usps/releases)
[![Marketplace](https://img.shields.io/badge/Marketplace-Default-41BDF5.svg)](https://hacs.xyz)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
<!-- ha-marketplace:exclude-end -->

> 📦 Part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/), a family of package-tracking integrations for Home Assistant that all publish the same parcel format, statuses and events, so they plug into cross-carrier automations and the optional [Parcel Aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator). Browse the other carriers on the website.
>
> 💬 Questions or feedback? Join the discussion on the [Home Assistant community](https://community.home-assistant.io/t/packages-postnl-dhl-nl-dpd-and-gls-parcel-integration/112433/).

A custom Home Assistant integration for two separate USPS sources:

- **Informed Delivery** discovers incoming packages for the addresses enrolled on your USPS account. No tracking numbers to type.
- **API Tracking** follows tracking numbers you enter, through USPS's official Tracking API with your own developer app.

Each config entry uses one source; you can add both.

> **Help wanted: API Tracking.** Informed Delivery is confirmed against real accounts with packages. API Tracking has not seen real package data yet, so its statuses may be incomplete. Have your own USPS developer app? See [#2](https://github.com/ha-parcel-integrations/ha-usps/issues/2).

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Options](#options)
- [Dynamic polling](#dynamic-polling)
- [Removal](#removal)
- [Sensors](#sensors)
- [Letter mail](#letter-mail)
- [Parcel status reference](#parcel-status-reference)
- [Events](#events)
- [Services](#services)
- [Examples](#examples)
- [Debugging](#debugging)
- [Troubleshooting](#troubleshooting)
- [Related integrations](#related-integrations)
- [Disclaimer](#disclaimer)
- [Contributing](#contributing)
- [License](#license)

## Features

- Informed Delivery automatically discovers packages for enrolled addresses, including their expected delivery day
- API Tracking follows the tracking codes you add, with optional event history
- Per-parcel sensor with the canonical status (`registered` / `in_transit` / `out_for_delivery` / `delivered` / …), the carrier's own status text and a tracking deep-link
- Summary sensors: incoming parcels, next delivery, recently delivered parcels
- Informed Delivery also announces the **letter mail** on its way, with the scan of each envelope as an image entity
- Read-only **Deliveries** calendar with the expected delivery days
- `usps.track_parcel` / `usps.untrack_parcel` services (API Tracking), so a dashboard button can add a parcel
- A `contents` note on each parcel, set with `usps.update_contents` or the `contents` field of `usps.track_parcel`; it titles the parcel's calendar event and shows on the next-delivery sensor
- Events + device triggers for no-code automations (parcel registered, status changed, delivered, delivery time changed, mail announced)
- Opt-in per-parcel status history
- Manual refresh button and a diagnostic last-update sensor

## Requirements

- Home Assistant 2025.12 or newer
- Informed Delivery: a USPS account with at least one address enrolled at [informeddelivery.usps.com](https://informeddelivery.usps.com)
- API Tracking: an app on the [USPS developer portal](https://developers.usps.com) with the Tracking API added, and its Consumer Key and Consumer Secret

Informed Delivery covers both packages and [scanned letter mail](#letter-mail). Sending parcels is not supported.

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (recommended)

1. Open the Marketplace and search for **USPS**.
2. Install it.
3. Restart Home Assistant.

Or click the button below to open it directly in the Marketplace:

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ha-parcel-integrations&repository=ha-usps&category=integration)

### Manual

Copy `custom_components/usps` into your `config/custom_components/` folder and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=usps)

Or set it up by hand: add the integration via **Settings → Devices & Services → Add Integration → USPS**, then choose a source.

### Informed Delivery

USPS currently blocks apps from signing in directly, so Home Assistant uses a session from a browser you have already signed in with. Sign in at [informeddelivery.usps.com](https://informeddelivery.usps.com), copy the value of the `dfdc00f11bc995e` cookie that `verified.usps.com` set, and paste it into the form along with your USPS username. [Step-by-step instructions per browser](docs/finding-the-session-cookie.md). The entry is created once USPS returns at least one address for the account.

Neither your password nor the cookie is stored; the cookie is exchanged once for a renewable token, which is kept and refreshed automatically while Home Assistant runs. After Home Assistant has been offline for a while that token expires, and Home Assistant asks you to paste a fresh cookie — sign in again in your browser and repeat the steps.

Packages appear by themselves; there is nothing to add.

### API Tracking

1. Create an app on the [USPS developer portal](https://developers.usps.com) and add the **Tracking** API to it.
2. Enter the app's **Consumer Key** and **Consumer Secret**. They are checked against USPS right away.
3. Add parcels via the integration's **Configure** dialog, the [`usps.track_parcel`](#services) service, or a [dashboard button](examples/dashboards/add_parcel_card.yaml). The tracking code is on your shipping confirmation email or the missed-delivery card.

If USPS stops accepting the key (for example after you rotate it), Home Assistant asks for new credentials.

## Options

Open **Configure** on the integration entry:

| Section | Option | Default | Description |
|---|---|---|---|
| Parcels (API Tracking only) | Add / remove | — | Manage the tracked tracking codes. Changes apply immediately, no restart. |
| Settings | Delivered parcels: filter by / amount | last 7 days | How long delivered parcels stay visible on the delivered sensor. |
| Settings | Include status history | off | Adds a `history` attribute per parcel with each status update. Only API Tracking reports history. |
| Settings (Informed Delivery only) | Hide USPS promotions that are not mail | off | Leaves out the [promotions USPS adds to your daily mail](#letter-mail) that never arrive in your mailbox. |

Polling isn't one of these settings: the integration polls on a dynamic,
status-driven schedule with nothing to configure.

## Dynamic polling

Polling isn't a setting here — the integration adjusts its own cadence to
what your tracked parcels are actually doing. The two sources behave a bit
differently, since only Informed Delivery can ever report a delivery window
and only API Tracking entries can run out of parcels to track:

- **Quiet hours** — no polling between 00:00–06:00 local time, aside from one
  catch-up check at each end of that window (around midnight and around 6
  AM), so an overnight update is never missed.
- **Hot (every 15 minutes)** — while any tracked parcel is out for delivery
  today, starting an hour before its delivery window opens (or immediately if
  no window is known yet — this is the fallback that always fires for an API
  Tracking entry, since that source never reports a delivery window at all).
- **Normal (every 45 minutes)** — for anything else still on its way.
- **Fully paused, API Tracking only** — once every tracked parcel has been
  delivered, or nothing is tracked at all, an API Tracking entry stops
  polling until you add a parcel back (adding one always triggers an
  immediate check, regardless of the pause). An Informed Delivery entry never
  fully stops: with nothing hot or in transit it keeps polling at the normal
  cadence, since that's also how a newly discovered package shows up.
- A small, fixed per-hub offset is added on top, so not every USPS hub out
  there polls at exactly the same second.

If you'd rather check on your own schedule, switch **Enable polling for
updates** off under **Settings → Devices & Services → USPS → ⋮ → System
options**. The scheduled checks then stop entirely, and you decide when to
look: press the **Refresh** button, or call `homeassistant.update_entity` from
an automation as often as you like. An Informed Delivery entry still renews
its sign-in with USPS every ten minutes in the background — that's what keeps
the entry from needing a new session cookie — but it fetches no packages or
mail while polling is off.

## Removal

Standard HA removal applies: **Settings → Devices & Services → USPS → ⋮ → Delete**. Nothing is stored on USPS's side.

## Sensors

| Entity | Description |
|---|---|
| `sensor.usps_incoming_parcels` | Number of active tracked parcels, full list under the `parcels` attribute |
| `sensor.usps_parcel_<code>` | One per tracked parcel; state is the canonical status, attributes carry the full normalised parcel |
| `sensor.usps_next_delivery` | Earliest expected delivery moment across all active parcels |
| `sensor.usps_en_route_to_pickup_point` | Active parcels bound for a pickup point but not there yet; list under the `parcels` attribute |
| `sensor.usps_awaiting_pickup` | Parcels held at a post office or ready for pickup; list under the `parcels` attribute |
| `sensor.usps_delivered_parcels` | Recently delivered parcels (see the retention option) |
| `sensor.usps_letters` | Informed Delivery only: announced letter mail — see [Letter mail](#letter-mail) |
| `calendar.usps_deliveries` | Read-only calendar of expected deliveries, no extra API calls |
| `sensor.usps_last_successful_update` | Diagnostic: when USPS was last polled successfully |

A delivered parcel moves from its per-parcel sensor to the delivered sensor automatically.

## Letter mail

Informed Delivery scans the outside of the letter mail on its way to your address, and this integration shows what USPS announces. **API Tracking entries have none of this** — it is an Informed Delivery feature.

| Entity | Description |
|---|---|
| `sensor.usps_letters` | How many pieces of mail USPS announced, full list under the `letters` attribute and the number that came with a scan under `with_scan` |
| `image.usps_letter_<name>` | One per scanned piece, named after the sender when USPS gives one; the scan is fetched through Home Assistant, so it works on any dashboard |

Today and yesterday are both checked, because USPS posts the day's mail in a morning batch — before it lands, "no mail yet" and "no mail today" look the same. Mail rides along with the parcel poll; there is no separate interval. A piece that drops out of the feed takes its image entity with it.

Not every piece has a sender — USPS does not name one for every scan — so a piece without one is listed under its own identifier instead. A piece without a scan is still counted, it just gets no image.

USPS sometimes adds its own promotions to the daily mail: an image with no address or postage that never arrives in your mailbox. By default they are counted like any other piece. Turn on **Hide USPS promotions that are not mail** under **Configure → Settings** to leave them out of the letters sensor, the image entities and the `usps_letter_announced` event.

**⋮ → Download diagnostics** includes the announced mail with every identifying value replaced by `**REDACTED**` — senders, mailpiece ids, barcodes and scan links all go. What stays is the shape of USPS's answer, which is exactly what an issue about missing mail needs, so it is safe to attach.

> **Only part of this feed has been confirmed on real mail so far.** If your letters sensor stays at 0 while [informeddelivery.usps.com](https://informeddelivery.usps.com) shows mail, turn on [debug logging](#debugging) — the integration writes an explicit warning describing what it received, and that warning is exactly what we need in an issue.

## Parcel status reference

The `status` field is the carrier-agnostic enum shared by the whole integration family. Informed Delivery only reaches `registered` / `in_transit` / `out_for_delivery` / `delivered` / `unknown`; API Tracking's broader vocabulary can plausibly reach every status below:

| Status | Meaning |
|---|---|
| `registered` | Announced / received by USPS |
| `in_transit` | In the sorting network |
| `out_for_delivery` | With the courier today |
| `at_pickup_point` | Waiting for you at a pickup location |
| `delivered` | Delivered |
| `returning` | Going back to the sender |
| `problem` | USPS reports an exception |
| `unknown` | Not yet scanned, or a status we have not mapped yet |

The carrier's own human-readable text is always available as `raw_status`.

## Events

The integration fires these on the event bus (also available as device triggers on the USPS device):

| Event | When |
|---|---|
| `usps_parcel_registered` | A new parcel appears in the active list |
| `usps_parcel_status_changed` | A parcel's canonical status changes (`old_status` / `new_status` in the payload), except the final hop to delivered |
| `usps_parcel_delivered` | A parcel is delivered |
| `usps_parcel_delivery_time_changed` | The expected delivery window changes |
| `usps_letter_announced` | Informed Delivery announces a piece of letter mail it has not shown before |

Every parcel payload is the full normalised parcel plus the hub's `device_id`; `usps_letter_announced` carries the letter's fields instead. Events are suppressed on the first refresh after start-up.

## Services

| Service | Fields | Description |
|---|---|---|
| `usps.track_parcel` | `tracking_code`, optional `config_entry_id`, optional `contents` | Start tracking through an API Tracking entry, optionally noting what is in the parcel |
| `usps.untrack_parcel` | `tracking_code`, optional `config_entry_id` | Stop tracking through an API Tracking entry |
| `usps.update_contents` | `tracking_code`, `contents`, optional `config_entry_id` | Set what is in a parcel, tracked or not; an empty `contents` clears it. It goes to every entry that lists the code; name one with `config_entry_id` (needed for a code none lists yet). |

`track_parcel` and `untrack_parcel` act on an API Tracking entry only and are not registered while only Informed Delivery is set up. `update_contents` works with any set-up entry.

The `contents` text you set titles the parcel's calendar event and shows on the next-delivery sensor.

## Examples

Ready-to-paste automations and dashboard snippets live in [`examples/`](examples/), including tracking a new parcel straight from a dashboard.

### Community Lovelace cards

Third-party cards that work with this integration's sensors:

- [jonisnet/ha-parcel-card](https://github.com/jonisnet/ha-parcel-card)
- [klaptafel/ha-package-tracker-card](https://github.com/klaptafel/ha-package-tracker-card)

## Debugging

To log sign-in as well, enable debug logging before adding the integration, in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.usps: debug
```

For an existing entry you can also use **Settings → Devices & Services → USPS → ⋮ → Enable debug logging**; disabling it again downloads the log.

The log never contains passwords, keys or tokens, and addresses are only logged as a short hash. It does contain USPS's own sign-in text, which can include your masked email address, so check it before posting. **⋮ → Download diagnostics** gives a redacted snapshot.

## Troubleshooting

- **A parcel shows `unknown`** — USPS has not scanned it yet (their API answers `not_found` until the first scan), or the code is wrong. It will pick up automatically once scanned.
- **A status logs "Unrecognised USPS status"** — please [open an issue](https://github.com/ha-parcel-integrations/ha-usps/issues/new?template=unrecognised_status.yml) with the logged line so the mapping can be extended.
- **"This USPS account has no address Informed Delivery can be read for"** — sign-in worked, but USPS returned no usable address for the account. Enroll one at [informeddelivery.usps.com](https://informeddelivery.usps.com) first, and check that it shows your mail and packages there.
- **Informed Delivery asks to sign in again** — the saved token expired, usually after Home Assistant was offline for a while. It cannot be renewed without you, because USPS now requires a browser to sign in; paste a fresh cookie by [finding the session cookie](docs/finding-the-session-cookie.md) again. A normal restart should not ask: the token is renewed as Home Assistant starts.
- **The letters sensor stays at 0** — if [informeddelivery.usps.com](https://informeddelivery.usps.com) shows mail for today and this does not, enable debug logging: the integration logs a warning naming exactly what USPS sent back. That line is what an issue needs. A day genuinely without mail is `0` with no warning at all.
- **"These credentials do not have the USPS Tracking product enabled"** — add the Tracking API to your app on the USPS developer portal.
- **"Could not reach USPS"** — a network problem or a temporary USPS outage. Try again later; if it keeps happening, attach a debug log to an issue.
- **"That browser session could not be used to sign in"** — the pasted cookie was not a live session: it was copied while signed out, from the wrong cookie, or it has since expired. Sign in again, copy a fresh value, and paste it straight away — see [finding the session cookie](docs/finding-the-session-cookie.md).

## Related integrations

This integration is part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/) — a family of
parcel-carrier integrations that all publish the same canonical parcel format,
statuses and events.

- [**Parcel Aggregator**](https://github.com/ha-parcel-integrations/ha-parcel-aggregator) rolls every installed carrier
  up into one set of sensors.
- Browse [the organisation](https://ha-parcel-integrations.github.io/) for the current list of supported carriers.

## Disclaimer

This is an independent, community-built project. It is not affiliated with, endorsed by, sponsored by, or supported by USPS, Home Assistant, or any other third party referenced in this project. Please don't contact USPS for support with this integration.

All third-party trademarks, trade names, product names, logos, and other brand assets are the property of their respective owners. References to them are solely to identify the relevant carrier or service and do not imply affiliation, sponsorship, or endorsement. Nothing in this project grants or implies any licence or right to use third-party brand assets.

This integration may rely on public, unofficial, or undocumented carrier interfaces, accessed with your own account or API key where required. These may change or be withdrawn without notice and may be subject to USPS's terms. Data is sent only to USPS's own services or those of its group; this project operates no servers of its own. You are responsible for ensuring that your use complies with applicable law and those terms. Use is at your own risk; see the [licence](LICENSE) for warranty limitations.

This integration uses USPS account and API surfaces supplied by the user.

## Contributing

Pull requests and issues are welcome. Please open an issue before
submitting a large change.

## License

[MIT](LICENSE)
