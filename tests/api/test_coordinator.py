"""Coordinator behaviour specific to explicit-code API Tracking."""

from unittest.mock import AsyncMock, MagicMock

from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.usps.api.client import TrackingRefusedError, USPSApiError
from custom_components.usps.api.coordinator import BACKOFF_BASE_SECONDS, USPSCoordinator
from custom_components.usps.api.parcels import normalize_api_tracking_parcel
from custom_components.usps.const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_PARCELS,
    CONF_TRACKING_CODE,
    DOMAIN,
    ParcelStatus,
)


async def test_429_uses_exponential_backoff_when_no_header(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, options={CONF_PARCELS: [{CONF_TRACKING_CODE: "9400"}]}
    )
    client = MagicMock()
    client.async_get_parcel = AsyncMock(
        side_effect=USPSApiError("HTTP 429", status_code=429)
    )
    coordinator = USPSCoordinator(hass, client, entry)
    with pytest.raises(UpdateFailed) as err:
        await coordinator._async_update_data()
    assert err.value.retry_after == BACKOFF_BASE_SECONDS * 2


async def test_tracking_refusal_names_usps_reason_instead_of_reauth(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, options={CONF_PARCELS: [{CONF_TRACKING_CODE: "9400"}]}
    )
    client = MagicMock()
    client.async_get_parcel = AsyncMock(
        side_effect=TrackingRefusedError(
            "HTTP 403 from tracking (Insufficient scope)", status_code=403
        )
    )
    coordinator = USPSCoordinator(hass, client, entry)
    with pytest.raises(
        UpdateFailed, match="refused the tracking request.*Insufficient scope"
    ):
        await coordinator._async_update_data()


async def test_delivered_codes_are_skipped_on_subsequent_polls(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, options={CONF_PARCELS: [{CONF_TRACKING_CODE: "9400"}]}
    )
    client = MagicMock()
    client.async_get_parcel = AsyncMock(
        return_value={
            "trackingNumber": "9400",
            "statusCategory": "Delivered",
            "trackingEvents": [],
        }
    )
    coordinator = USPSCoordinator(hass, client, entry)
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    assert client.async_get_parcel.call_count == 1


async def test_per_code_failure_keeps_last_good_payload(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, options={CONF_PARCELS: [{CONF_TRACKING_CODE: "9400"}]}
    )
    client = MagicMock()
    client.async_get_parcel = AsyncMock(
        side_effect=[
            {
                "trackingNumber": "9400",
                "statusCategory": "Accepted",
                "trackingEvents": [],
            },
            USPSApiError("HTTP 500", status_code=500),
        ]
    )
    coordinator = USPSCoordinator(hass, client, entry)
    first = await coordinator._async_update_data()
    assert await coordinator._async_update_data() == first


async def test_a_failed_first_fetch_keeps_the_parcel_and_the_polling(hass):
    """A delivered parcel next to it must not let polling stop."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_PARCELS: [
                {CONF_TRACKING_CODE: "9401"},
                {CONF_TRACKING_CODE: "9400"},
            ],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
        },
    )
    entry.add_to_hass(hass)

    async def _get(code):
        if code == "9400":
            raise USPSApiError("HTTP 500", status_code=500)
        return {
            "trackingNumber": code,
            "statusCategory": "Accepted" if code == "9400" else "Delivered",
            "trackingEvents": [],
        }

    client = MagicMock()
    client.async_get_parcel = AsyncMock(side_effect=_get)
    coordinator = USPSCoordinator(hass, client, entry)

    # The second poll skips the delivered parcel, so every fetch in it fails.
    for _ in range(2):
        data = await coordinator._async_update_data()

        assert [parcel["barcode"] for parcel in data] == ["9400"]
        assert data[0]["status"] == ParcelStatus.UNKNOWN
        assert coordinator.update_interval is not None


async def test_a_failed_first_fetch_does_not_fake_a_delivery(hass):
    """After a restart, a parcel delivered long ago may fail its first fetch."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_PARCELS: [
                {CONF_TRACKING_CODE: "9400"},
                {CONF_TRACKING_CODE: "9401"},
            ],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
        },
    )
    entry.add_to_hass(hass)
    failing = True

    async def _get(code):
        if failing and code == "9401":
            raise USPSApiError("HTTP 500", status_code=500)
        return {
            "trackingNumber": code,
            "statusCategory": "Accepted" if code == "9400" else "Delivered",
            "trackingEvents": [],
        }

    client = MagicMock()
    client.async_get_parcel = AsyncMock(side_effect=_get)
    coordinator = USPSCoordinator(hass, client, entry)

    fired = []
    for suffix in ("parcel_registered", "parcel_status_changed", "parcel_delivered"):
        hass.bus.async_listen(f"{DOMAIN}_{suffix}", lambda e: fired.append(e))

    await coordinator._async_update_data()
    await coordinator._async_update_data()
    failing = False
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(coordinator.delivered) == 1
    assert fired == []


async def test_a_failed_fetch_does_not_forget_an_unknown_parcel(hass):
    """Its delivery must still fire when a request failed in between."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_PARCELS: [
                {CONF_TRACKING_CODE: "9400"},
                {CONF_TRACKING_CODE: "9401"},
            ],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
        },
    )
    entry.add_to_hass(hass)
    step = "unknown"

    async def _get(code):
        if code == "9401" and step == "unknown":
            return None
        if code == "9401" and step == "failing":
            raise USPSApiError("HTTP 500", status_code=500)
        return {
            "trackingNumber": code,
            "statusCategory": "Accepted" if code == "9400" else "Delivered",
            "trackingEvents": [],
        }

    client = MagicMock()
    client.async_get_parcel = AsyncMock(side_effect=_get)
    coordinator = USPSCoordinator(hass, client, entry)

    fired = []
    for suffix in ("parcel_registered", "parcel_status_changed", "parcel_delivered"):
        hass.bus.async_listen(f"{DOMAIN}_{suffix}", lambda e: fired.append(e))

    await coordinator._async_update_data()
    step = "failing"
    await coordinator._async_update_data()
    step = "delivered"
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(coordinator.delivered) == 1
    assert [event.event_type for event in fired] == [f"{DOMAIN}_parcel_delivered"]


async def test_delivery_transition_fires_only_delivered_event(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, options={CONF_PARCELS: [{CONF_TRACKING_CODE: "9400"}]}
    )
    client = MagicMock()
    client.async_get_parcel = AsyncMock()
    coordinator = USPSCoordinator(hass, client, entry)

    coordinator._known_state = {"9400": ParcelStatus.IN_TRANSIT}
    coordinator._known_delivery_times = {"9400": (None, None)}
    events = []
    hass.bus.async_listen("usps_parcel_delivered", lambda event: events.append(event))
    coordinator._fire_change_events(
        [
            normalize_api_tracking_parcel(
                {
                    "trackingNumber": "9400",
                    "statusCategory": "Delivered",
                    "trackingEvents": [
                        {
                            "eventType": "Delivered",
                            "eventTimestamp": "2026-01-02T10:00:00Z",
                        }
                    ],
                }
            )
        ]
    )
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_a_parcel_the_delivered_list_leaves_out_still_fires_delivered(hass):
    """The retention option limits the delivered sensor, never the events."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_PARCELS: [
                {CONF_TRACKING_CODE: "9400"},
                {CONF_TRACKING_CODE: "9401"},
            ],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 1,
        },
    )
    client = MagicMock()
    coordinator = USPSCoordinator(hass, client, entry)
    events = []
    hass.bus.async_listen("usps_parcel_delivered", lambda event: events.append(event))

    def sample(code, category):
        return {
            "trackingNumber": code,
            "statusCategory": category,
            "trackingEvents": [],
        }

    client.async_get_parcel = AsyncMock(
        side_effect=lambda code: sample(code, "In Transit")
    )
    await coordinator._async_update_data()
    client.async_get_parcel = AsyncMock(
        side_effect=lambda code: sample(code, "Delivered")
    )
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert sorted(event.data["barcode"] for event in events) == ["9400", "9401"]
    assert len(coordinator.delivered) == 1
