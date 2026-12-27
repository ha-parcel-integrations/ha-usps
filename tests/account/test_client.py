"""Tests for isolated Informed Delivery token handling."""

from itertools import pairwise
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
import pytest

from custom_components.usps.account.client import (
    InformedDeliveryClient,
    InformedDeliveryTokenExpired,
)
from custom_components.usps.account.coordinator import (
    KEEPALIVE_TICK,
    InformedDeliveryCoordinator,
)
from custom_components.usps.api.client import USPSApiError, USPSAuthError


async def test_refresh_replaces_both_rotating_tokens():
    response = AsyncMock(status=200)
    response.json = AsyncMock(
        return_value={"access_token": "new-access", "refresh_token": "new-refresh"}
    )
    context = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    session = MagicMock()
    session.post.return_value = context
    client = InformedDeliveryClient("old-access", "old-refresh", session)
    await client.async_refresh()
    assert client.refresh_token == "new-refresh"


async def test_100_item_inbox_cap_warns(caplog):
    response = AsyncMock(status=200)
    response.json = AsyncMock(
        return_value={
            "inboundPackages": [
                {"trackingNumber": str(number)} for number in range(100)
            ]
        }
    )
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    packages = await InformedDeliveryClient(
        "access", "refresh", session
    ).async_get_packages("12345678901")
    assert len(packages) == 100
    assert "may be truncated" in caplog.text


async def test_401_with_unrecognised_code_is_a_revoked_session():
    response = AsyncMock(status=401)
    response.json = AsyncMock(return_value={"code": "SOMETHING_ELSE"})
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    with pytest.raises(USPSAuthError, match="revoked"):
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )


async def test_401_with_unparseable_body_is_treated_as_expired():

    response = AsyncMock(status=401)
    response.json = AsyncMock(side_effect=ValueError("bad json"))
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    with pytest.raises(InformedDeliveryTokenExpired):
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )


async def test_non_200_non_special_status_is_an_api_error():
    response = AsyncMock(status=500)
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    with pytest.raises(USPSApiError):
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )


async def test_unexpected_non_dict_body_is_an_api_error():
    response = AsyncMock(status=200)
    response.json = AsyncMock(return_value=["not", "a", "dict"])
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    with pytest.raises(USPSApiError, match="unexpected"):
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )


async def test_empty_204_inbox_is_not_an_error():
    response = AsyncMock(status=204)
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    assert (
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )
        == []
    )


async def test_rate_limit_preserves_retry_after():
    response = AsyncMock(status=429, headers={"Retry-After": "30"})
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    with pytest.raises(USPSApiError) as err:
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )
    assert err.value.retry_after == 30


async def test_unparseable_retry_after_is_safe():
    response = AsyncMock(status=429, headers={"Retry-After": "later"})
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    with pytest.raises(USPSApiError) as err:
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )
    assert err.value.retry_after is None


async def test_html_edge_page_is_an_api_error():
    response = AsyncMock(status=200)
    response.json = AsyncMock(side_effect=ValueError("unexpected mimetype"))
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    with pytest.raises(USPSApiError, match="unparseable"):
        await InformedDeliveryClient("access", "refresh", session).async_get_packages(
            "12345678901"
        )


async def test_inbox_coordinator_keeps_detected_duplicate_and_marks_provenance(hass):
    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    detected = {
        "trackingNumber": "9400",
        "_user_added": False,
        "deliveryInfo": {"statusCategory": "Out for Delivery"},
    }
    added = {
        "trackingNumber": "9400",
        "_user_added": True,
        "deliveryInfo": {"statusCategory": "Delivered"},
    }
    client.async_get_packages.return_value = [detected, added]
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    parcels = await coordinator._async_update_data()
    assert len(parcels) == 1
    assert parcels[0]["raw"] is detected
    assert detected["_duplicate_sources"] == ["addedPackages"]


async def test_temporary_inbox_failure_keeps_last_good_data(hass):
    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    client.async_get_packages.side_effect = [
        [
            {
                "trackingNumber": "9400",
                "deliveryInfo": {"statusCategory": "Out for Delivery"},
            }
        ],
        USPSApiError("HTTP 500"),
    ]
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    first = await coordinator._async_update_data()
    assert await coordinator._async_update_data() == first


async def test_inbox_error_after_a_renewal_keeps_last_good_data(hass):
    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    client.refresh_generation = 1
    client.async_get_packages.side_effect = [
        [
            {
                "trackingNumber": "9400",
                "deliveryInfo": {"statusCategory": "Out for Delivery"},
            }
        ],
        InformedDeliveryTokenExpired("expired"),
        USPSApiError("HTTP 503", status_code=503),
    ]
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    first = await coordinator._async_update_data()
    assert first
    with patch.object(hass.config_entries, "async_update_entry"):
        assert await coordinator._async_update_data() == first
    assert client.async_refresh.await_count == 1


async def test_keepalive_starts_reauth_after_dead_refresh(hass):
    entry = MagicMock(entry_id="entry", data={"source": "informed_delivery"})
    client = MagicMock()
    client.async_refresh = AsyncMock(side_effect=USPSAuthError("dead"))
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    captured = {}
    with patch(
        "custom_components.usps.account.coordinator.async_track_time_interval",
        side_effect=lambda _hass, callback, _interval: (
            captured.setdefault("callback", callback) or MagicMock()
        ),
    ):
        coordinator.async_start_keepalive()
    await captured["callback"](None)
    entry.async_start_reauth.assert_called_once_with(hass)


def test_keepalive_interval_stays_inside_refresh_lifetime(hass):
    client = MagicMock()
    entry = MagicMock(entry_id="entry", data={})
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    assert coordinator.update_interval.total_seconds() < 15 * 60


def test_current_tier_and_delivered_codes_properties(hass):
    client = MagicMock()
    entry = MagicMock(entry_id="entry", data={})
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    assert coordinator.current_tier_minutes == 10
    assert coordinator.delivered_codes == set()


async def test_keepalive_success_persists_the_rotated_refresh_token(hass):
    entry = MagicMock(entry_id="entry", data={"source": "informed_delivery"})
    client = MagicMock()
    client.async_refresh = AsyncMock(return_value=None)
    client.refresh_token = "new-refresh"
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    captured = {}
    with patch(
        "custom_components.usps.account.coordinator.async_track_time_interval",
        side_effect=lambda _hass, callback, _interval: (
            captured.setdefault("callback", callback) or MagicMock()
        ),
    ):
        coordinator.async_start_keepalive()
    with patch.object(hass.config_entries, "async_update_entry") as update_entry:
        await captured["callback"](None)
    update_entry.assert_called_once()
    assert update_entry.call_args.kwargs["data"]["refresh_token"] == "new-refresh"


async def test_token_expired_refreshes_once_and_retries(hass):
    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    client.refresh_generation = 1
    client.refresh_token = "new-refresh"
    client.async_get_packages.side_effect = [
        InformedDeliveryTokenExpired("expired"),
        [{"trackingNumber": "9400", "deliveryInfo": {"statusCategory": "Delivered"}}],
    ]
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    with patch.object(hass.config_entries, "async_update_entry") as update_entry:
        parcels = await coordinator._async_update_data()
    assert client.async_refresh.await_count == 1
    assert update_entry.called
    assert coordinator.delivered and coordinator.delivered[0]["barcode"] == "9400"
    assert parcels == []


async def test_token_expired_dead_refresh_chain_raises_auth_failed(hass):

    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    client.refresh_generation = 1
    client.async_get_packages.side_effect = InformedDeliveryTokenExpired("expired")
    client.async_refresh.side_effect = USPSAuthError("dead chain", status_code=400)
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_auth_error_directly_raises_auth_failed(hass):

    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    client.async_get_packages.side_effect = USPSAuthError("revoked", status_code=401)
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_api_error_with_no_last_good_data_raises_update_failed(hass):

    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    client.async_get_packages.side_effect = USPSApiError("HTTP 500")
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


def test_keepalive_registers_an_unload_callback(hass):
    client = MagicMock()
    entry = MagicMock(entry_id="entry", data={})
    coordinator = InformedDeliveryCoordinator(hass, client, entry)
    cancel = MagicMock()
    with patch(
        "custom_components.usps.account.coordinator.async_track_time_interval",
        return_value=cancel,
    ) as tracker:
        assert coordinator.async_start_keepalive() is cancel
    assert tracker.call_args.args[2] == KEEPALIVE_TICK


class _FakeUsps:
    """A token chain that dies 15 minutes after its last renewal.

    Setup renews it at second 0. The keepalive ticks start ``phase`` seconds
    later, because in a running Home Assistant the two never line up.
    """

    def __init__(self, hass, freezer, outage=(0, 0), error=None, phase=2, takes=10):
        self.freezer = freezer
        self.start = dt_util.utcnow()
        self.outage = outage
        self.error = error or aiohttp.ClientConnectionError("down")
        self.takes = takes
        self.renewed = 0
        self.attempts = []
        self.entry = MagicMock(entry_id="entry", data={})
        self.client = MagicMock(access_token="a", refresh_token="r")
        self.client.async_refresh = AsyncMock(side_effect=self._refresh)
        self.coordinator = InformedDeliveryCoordinator(hass, self.client, self.entry)
        with patch(
            "custom_components.usps.account.coordinator.async_track_time_interval"
        ) as tracker:
            self.coordinator.async_start_keepalive()
        _, self.tick, interval = tracker.call_args.args
        self.interval = interval.total_seconds()
        self.next_tick = phase + self.interval

    @property
    def now(self):
        return (dt_util.utcnow() - self.start).total_seconds()

    async def _refresh(self):
        started = self.now
        self.attempts.append(started)
        if self.outage[0] <= started < self.outage[1]:
            self.freezer.tick(self.takes)
            raise self.error
        if started - self.renewed > 15 * 60:
            raise USPSAuthError("dead chain", status_code=400)
        self.freezer.tick(1)
        self.renewed = started

    async def run(self, hass, until):
        """Run setup and then every tick up to ``until`` seconds."""
        with patch.object(hass.config_entries, "async_update_entry"):
            if not self.attempts:
                await self.coordinator.async_restore_session()
            while self.next_tick <= until:
                if self.next_tick >= self.now:
                    self.freezer.tick(self.next_tick - self.now)
                    await self.tick(None)
                self.next_tick += self.interval


async def test_keepalive_renews_every_ten_minutes(hass, freezer):
    usps = _FakeUsps(hass, freezer)
    await usps.run(hass, 3000)
    assert usps.attempts == [0, 602, 1202, 1802, 2402]


@pytest.mark.parametrize("phase", [0, 2, 4])
@pytest.mark.parametrize("takes", [0, 10])
@pytest.mark.parametrize("start", [1, 300, 590, 601, 605, 1201])
async def test_keepalive_survives_a_router_restart(hass, freezer, start, takes, phase):
    """An outage just before a renewal is the worst moment for it."""
    usps = _FakeUsps(
        hass, freezer, outage=(start, start + 285), phase=phase, takes=takes
    )
    await usps.run(hass, 2200)
    usps.entry.async_start_reauth.assert_not_called()
    assert usps.renewed > start


async def test_keepalive_stops_after_a_refused_chain(hass, freezer):
    usps = _FakeUsps(hass, freezer, outage=(300, 300 + 20 * 60))
    await usps.run(hass, 2 * 3600)
    usps.entry.async_start_reauth.assert_called_once_with(hass)


async def test_keepalive_continues_after_an_unusable_answer(hass, freezer):
    """It starts a reauth like HTTP 400 does, but does not stop the renewals."""
    usps = _FakeUsps(
        hass, freezer, outage=(600, 610), error=USPSAuthError("no token in the answer")
    )
    await usps.run(hass, 900)
    usps.entry.async_start_reauth.assert_called_once_with(hass)
    await usps.run(hass, 1300)
    assert usps.attempts == [0, 602, 1202]


@pytest.mark.parametrize(
    ("error", "attempts"),
    [
        (TimeoutError(), [602, 642, 682, 722, 762, 802, 842, 877, 897]),
        (aiohttp.ClientError(), [602, 642, 682, 722, 762, 802, 842, 877, 897]),
        # USPS answered, so hurrying would only add load.
        (USPSApiError("HTTP 503", status_code=503), [602, 852]),
        (USPSApiError("HTTP 429", status_code=429, retry_after=60), [602, 852]),
        (USPSApiError("HTTP 429", status_code=429, retry_after=280), [602, 892]),
    ],
)
async def test_the_answer_chooses_the_next_attempt(hass, freezer, error, attempts):
    usps = _FakeUsps(hass, freezer, outage=(1, 10**9), error=error)
    await usps.run(hass, 900)
    assert usps.attempts == [0, *attempts]


@pytest.mark.parametrize(
    "error", [TimeoutError(), USPSApiError("HTTP 503", status_code=503)]
)
async def test_keepalive_slows_down_once_the_chain_must_be_dead(hass, freezer, error):
    usps = _FakeUsps(hass, freezer, outage=(1, 10**9), error=error)
    await usps.run(hass, 2 * 3600)
    late = [t for t in usps.attempts if t > 900]
    assert late
    assert all(b - a >= 600 for a, b in pairwise(late))


async def _poll_with_an_expired_access_token(usps, hass):
    usps.entry.data = {"addresses": [{"zip11": "1"}]}
    usps.coordinator._last_good = [{"barcode": "must not hide a renewal error"}]
    usps.client.refresh_generation = 0
    usps.client.async_get_packages = AsyncMock(
        side_effect=InformedDeliveryTokenExpired("expired")
    )
    with patch.object(hass.config_entries, "async_update_entry"):
        await usps.coordinator._async_update_data()


async def test_a_poll_waits_after_a_renewal_error_of_the_keepalive(hass, freezer):
    unavailable = USPSApiError("HTTP 503", status_code=503)
    usps = _FakeUsps(hass, freezer, outage=(600, 610), error=unavailable)
    await usps.run(hass, 712)
    with pytest.raises(UpdateFailed) as excinfo:
        await _poll_with_an_expired_access_token(usps, hass)
    assert excinfo.value.retry_after == 140
    assert usps.attempts == [0, 602], "the poll renewed too early"
    await usps.run(hass, 900)
    assert usps.attempts == [0, 602, 852]
    usps.entry.async_start_reauth.assert_not_called()


@pytest.mark.parametrize(
    ("asked", "waits"), [(None, 240), (60, 240), (300, 300)], ids=str
)
async def test_the_keepalive_waits_after_a_renewal_error_of_a_poll(
    hass, freezer, asked, waits
):
    throttled = USPSApiError("HTTP 429", status_code=429, retry_after=asked)
    usps = _FakeUsps(hass, freezer, outage=(500, 510), error=throttled)
    await usps.run(hass, 502)
    with pytest.raises(UpdateFailed) as excinfo:
        await _poll_with_an_expired_access_token(usps, hass)
    assert excinfo.value.retry_after == waits
    await usps.run(hass, 890)
    assert usps.attempts == [0, 502, 512 + waits]


@pytest.mark.parametrize("first", ["poll", "keepalive"])
async def test_nobody_renews_a_refused_chain(hass, freezer, first):
    refused = USPSAuthError("dead chain", status_code=400)
    usps = _FakeUsps(hass, freezer, outage=(500, 10**9), error=refused)
    if first == "keepalive":
        await usps.run(hass, 602)
    else:
        await usps.run(hass, 502)
        with pytest.raises(ConfigEntryAuthFailed):
            await _poll_with_an_expired_access_token(usps, hass)
    attempts = list(usps.attempts)
    assert len(attempts) == 2
    with pytest.raises(ConfigEntryAuthFailed):
        await _poll_with_an_expired_access_token(usps, hass)
    await usps.run(hass, 3600)
    assert usps.attempts == attempts


async def test_keepalive_leaves_a_running_renewal_alone(hass, freezer):
    usps = _FakeUsps(hass, freezer)
    async with usps.coordinator._refresh_lock:
        await usps.tick(None)
    assert usps.attempts == []


def _row(code, category, **extra):
    return {
        "trackingNumber": code,
        "deliveryInfo": {"statusCategory": category},
        **extra,
    }


async def _inbox_coordinator(hass, *polls):
    entry = MagicMock(entry_id="entry", data={"addresses": [{"zip11": "12345678901"}]})
    client = AsyncMock()
    client.async_get_packages.side_effect = list(polls)
    events = []
    for name in (
        "registered",
        "status_changed",
        "delivered",
        "delivery_time_changed",
    ):
        # ``@callback`` matters: an undecorated listener runs in the executor,
        # and these assertions are about the order the events were fired in.
        hass.bus.async_listen(
            f"usps_parcel_{name}",
            callback(lambda event, name=name: events.append(name)),
        )
    return InformedDeliveryCoordinator(hass, client, entry), events


async def test_inbox_events_stay_silent_on_the_first_refresh(hass):
    coordinator, events = await _inbox_coordinator(
        hass, [_row("9400", "Out for Delivery")]
    )
    assert coordinator.last_success_time is None
    await coordinator._async_update_data()
    await hass.async_block_till_done()
    assert events == []
    assert coordinator.last_success_time is not None


async def test_inbox_fires_registered_status_changed_and_delivered(hass):
    coordinator, events = await _inbox_coordinator(
        hass,
        [_row("9400", "Out for Delivery")],
        [_row("9400", "Out for Delivery"), _row("9500", "Out for Delivery")],
        [_row("9400", "Delivered"), _row("9500", "Out for Delivery")],
        [_row("9400", "Delivered"), _row("9500", "Out for Delivery")],
    )
    for _ in range(4):
        await coordinator._async_update_data()
    await hass.async_block_till_done()
    assert events == ["registered", "delivered"]


async def test_inbox_fires_status_changed_when_not_delivered(hass):
    coordinator, events = await _inbox_coordinator(
        hass,
        [_row("9400", "Out for Delivery")],
        [_row("9400", "In Transit")],
    )
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    await hass.async_block_till_done()
    assert events == ["status_changed"]


async def test_inbox_ignores_a_parcel_first_seen_delivered(hass):
    coordinator, events = await _inbox_coordinator(
        hass,
        [_row("9400", "Out for Delivery")],
        [_row("9400", "Out for Delivery"), _row("9500", "Delivered")],
    )
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    await hass.async_block_till_done()
    assert events == []


async def test_inbox_fires_delivery_time_changed(hass):
    coordinator, events = await _inbox_coordinator(
        hass,
        [_row("9400", "Out for Delivery")],
        [_row("9400", "Out for Delivery")],
    )
    await coordinator._async_update_data()
    with patch(
        "custom_components.usps.account.coordinator.normalize_informed_delivery_parcel",
        side_effect=lambda row, **_: {
            "barcode": "9400",
            "status": "out_for_delivery",
            "delivered": False,
            "planned_from": "2026-10-25T09:00:00+00:00",
            "planned_to": "2026-10-25T17:00:00+00:00",
        },
    ):
        await coordinator._async_update_data()
    await hass.async_block_till_done()
    assert events == ["delivery_time_changed"]


async def test_inbox_failure_keeps_the_previous_success_time(hass):
    coordinator, _ = await _inbox_coordinator(
        hass, [_row("9400", "In Transit")], USPSApiError("HTTP 500")
    )
    await coordinator._async_update_data()
    stamped = coordinator.last_success_time
    await coordinator._async_update_data()
    assert coordinator.last_success_time == stamped


async def test_inbox_events_carry_the_device_id(hass):
    coordinator, _ = await _inbox_coordinator(hass, [_row("9400", "In Transit")])
    device = MagicMock(id="device-1")
    with patch(
        "custom_components.usps.account.coordinator.dr.async_entries_for_config_entry",
        return_value=[device],
    ):
        assert coordinator._device_id() == "device-1"
        assert coordinator._device_id() == "device-1"


def _get_session(response):
    session = MagicMock()
    session.get.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    return session


async def test_mail_search_hands_back_the_raw_body_and_warns_at_the_cap(caplog):
    response = AsyncMock(status=200)
    response.json = AsyncMock(
        return_value={"mailpieces": [{"mailpieceID": str(n)} for n in range(100)]}
    )
    session = MagicMock()
    session.post.return_value = MagicMock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    payload = await InformedDeliveryClient(
        "access", "refresh", session
    ).async_get_mail_pieces("12345678901", "2026-10-25")
    assert len(payload["mailpieces"]) == 100
    assert "truncated at the 100-piece limit" in caplog.text
    body = session.post.call_args.kwargs["json"]
    assert body["deliveryDate"] == "2026-10-25"
    assert body["maxMailPieces"] == 100


async def test_a_relative_scan_href_is_resolved_against_the_image_host():
    response = AsyncMock(status=200)
    response.read = AsyncMock(return_value=b"jpeg")
    session = _get_session(response)
    client = InformedDeliveryClient("access", "refresh", session)

    assert await client.async_get_image("/images/scan_1.jpg") == b"jpeg"
    url = session.get.call_args.args[0]
    assert url == (
        "https://apis-id.usps.com/informed-delivery-images/v2/images/scan_1.jpg"
    )

    await client.async_get_image("https://example.invalid/scan.jpg")
    assert session.get.call_args.args[0] == "https://example.invalid/scan.jpg"


async def test_a_missing_scan_is_none_rather_than_an_error(caplog):
    response = AsyncMock(status=404)
    client = InformedDeliveryClient("access", "refresh", _get_session(response))
    assert await client.async_get_image("/images/gone.jpg") is None
    assert "scan image returned HTTP 404" in caplog.text


async def test_an_expired_token_is_refreshed_once_before_refetching_a_scan(hass):
    client = MagicMock(spec=InformedDeliveryClient)
    client.access_token = "fresh"
    client.refresh_token = "rotated"
    client.refresh_generation = 0
    client.async_refresh = AsyncMock()
    client.async_get_image = AsyncMock(
        side_effect=[InformedDeliveryTokenExpired("expired"), b"jpeg"]
    )
    entry = MagicMock(spec=ConfigEntry, data={}, options={}, entry_id="e")
    coordinator = InformedDeliveryCoordinator(hass, client, entry)

    with patch.object(coordinator, "_persist_tokens") as persist:
        assert await coordinator.async_get_letter_image("/images/scan.jpg") == b"jpeg"
    client.async_refresh.assert_awaited_once()
    persist.assert_called_once()
