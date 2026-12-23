"""Tests for the contents action, the track_parcel field and the store lifecycle."""

from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.usps.account.coordinator import InformedDeliveryCoordinator
from custom_components.usps.api import coordinator as module
from custom_components.usps.api.coordinator import USPSCoordinator
from custom_components.usps.const import (
    CONF_CONSUMER_KEY,
    CONF_CONSUMER_SECRET,
    CONF_PARCELS,
    CONF_REFRESH_TOKEN,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_API_TRACKING,
    SOURCE_INFORMED_DELIVERY,
)
from custom_components.usps.services import async_setup_services

API_CODE = "9400111899223197428490"
OTHER_API_CODE = "9400111899223197428491"
ID_CODE = "9400111899223197428499"
ID_DELIVERED_CODE = "9400111899223197428498"
UNTRACKED = "9400111899223197428000"
API_GET = "custom_components.usps.api.client.ApiTrackingClient.async_get_parcel"
ID_PACKAGES = (
    "custom_components.usps.account.client.InformedDeliveryClient.async_get_packages"
)
ID_MAIL = (
    "custom_components.usps.account.client.InformedDeliveryClient.async_get_mail_pieces"
)
ID_REFRESH = "custom_components.usps.account.client.exchange_refresh_token"
STORE_KEY = f"{DOMAIN}.contents.%s"


async def _api_payload(code):
    return {"trackingNumber": code, "statusCategory": "In Transit"}


def _packages():
    return [
        {
            "trackingNumber": ID_CODE,
            "deliveryInfo": {
                "statusCategory": "Out for Delivery",
                "deliveryDate": "2099-01-02",
            },
        },
        {
            "trackingNumber": ID_DELIVERED_CODE,
            "deliveryInfo": {"statusCategory": "Delivered"},
        },
    ]


@contextmanager
def _polls(packages=None):
    with (
        patch(API_GET, new=AsyncMock(side_effect=_api_payload)),
        patch(
            ID_REFRESH,
            new=AsyncMock(return_value={"access_token": "a", "refresh_token": "r"}),
        ),
        patch(ID_MAIL, new=AsyncMock(return_value={"mailpieces": []})),
        patch(
            ID_PACKAGES,
            new=AsyncMock(return_value=_packages() if packages is None else packages),
        ),
    ):
        yield


async def _setup(hass, codes=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SOURCE: SOURCE_API_TRACKING,
            CONF_CONSUMER_KEY: "key",
            CONF_CONSUMER_SECRET: "secret",
        },
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes or []]},
    )
    entry.add_to_hass(hass)
    with _polls():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _setup_id(hass, packages=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SOURCE: SOURCE_INFORMED_DELIVERY,
            "access_token": "access",
            CONF_REFRESH_TOKEN: "refresh",
            "addresses": [{"zip11": "12345678901"}],
        },
    )
    entry.add_to_hass(hass)
    with _polls(packages):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _call(hass, service: str, data: dict) -> None:
    with _polls():
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
        await hass.async_block_till_done()
        # A refresh requested inside the debouncer's cooldown runs after it.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()


def _contents(entry, code):
    parcels = {
        p["barcode"]: p
        for p in [
            *entry.runtime_data.coordinator.data,
            *entry.runtime_data.coordinator.delivered,
        ]
    }
    return parcels[code]["contents"]


def _store(entry):
    return entry.runtime_data.coordinator.contents_store


async def test_a_parcel_has_no_contents_without_a_stored_value(hass):
    entry = await _setup(hass, [API_CODE])
    assert _contents(entry, API_CODE) is None


async def test_update_contents_sets_replaces_and_clears(hass):
    entry = await _setup(hass, [API_CODE])

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": " Running  shoes "},
    )
    assert _contents(entry, API_CODE) == "Running shoes"

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Winter socks"},
    )
    assert _contents(entry, API_CODE) == "Winter socks"

    await _call(
        hass, "update_contents", {CONF_TRACKING_CODE: API_CODE, "contents": "  "}
    )
    assert _contents(entry, API_CODE) is None


async def test_update_contents_without_text_clears(hass):
    entry = await _setup(hass, [API_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )

    await _call(hass, "update_contents", {CONF_TRACKING_CODE: API_CODE})

    assert _contents(entry, API_CODE) is None


async def test_update_contents_normalizes_the_code(hass):
    entry = await _setup(hass, ["abc123"])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: " abc123 ", "contents": "Running shoes"},
    )
    assert _store(entry).get("ABC123") == "Running shoes"


async def test_update_contents_works_for_a_code_that_is_not_tracked(hass):
    entry = await _setup(hass, [API_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: UNTRACKED, "contents": "Running shoes"},
    )

    assert _store(entry).get(UNTRACKED) == "Running shoes"
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: API_CODE}]


async def test_update_contents_reapplies_only_when_something_changed(hass):
    entry = await _setup(hass, [API_CODE])
    coordinator = entry.runtime_data.coordinator
    data = {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"}
    with patch.object(coordinator, "async_update_listeners") as notify:
        await _call(hass, "update_contents", data)
        assert notify.call_count == 1
        await _call(hass, "update_contents", data)
        assert notify.call_count == 1
        await _call(hass, "update_contents", {CONF_TRACKING_CODE: UNTRACKED})
        assert notify.call_count == 1


async def test_an_unchanged_value_writes_nothing(hass):
    entry = await _setup(hass, [API_CODE])
    store = _store(entry)
    with patch.object(store._store, "async_delay_save") as save:
        assert store.async_set(API_CODE, "Running shoes") is True
        assert save.call_count == 1
        assert store.async_set(API_CODE, " Running shoes ") is False
        assert store.async_set(UNTRACKED, None) is False
        assert save.call_count == 1


async def test_update_contents_rejects_an_empty_code(hass):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await _call(hass, "update_contents", {CONF_TRACKING_CODE: " "})


async def test_update_contents_needs_a_loaded_entry(hass):
    async_setup_services(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "update_contents", {CONF_TRACKING_CODE: API_CODE}, blocking=True
        )


async def test_update_contents_ignores_an_entry_that_is_not_loaded(hass):
    entry = await _setup(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
        )


async def test_track_parcel_stores_contents_for_a_new_code(hass):
    entry = await _setup(hass)
    await _call(
        hass,
        "track_parcel",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: API_CODE}]
    assert _contents(entry, API_CODE) == "Running shoes"


async def test_track_parcel_without_contents_is_unchanged(hass):
    entry = await _setup(hass)
    await _call(hass, "track_parcel", {CONF_TRACKING_CODE: API_CODE})

    assert _store(entry).get(API_CODE) is None
    assert _contents(entry, API_CODE) is None


async def test_track_parcel_replaces_and_clears_contents_of_a_tracked_code(hass):
    entry = await _setup(hass, [API_CODE])
    track = {CONF_TRACKING_CODE: API_CODE}

    await _call(hass, "track_parcel", {**track, "contents": "Running shoes"})
    assert _contents(entry, API_CODE) == "Running shoes"

    await _call(hass, "track_parcel", {**track, "contents": "Winter socks"})
    assert _contents(entry, API_CODE) == "Winter socks"

    await _call(hass, "track_parcel", {**track, "contents": ""})
    assert _contents(entry, API_CODE) is None
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: API_CODE}]


async def test_track_parcel_unchanged_contents_reapplies_nothing(hass):
    entry = await _setup(hass, [API_CODE])
    data = {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"}
    with patch.object(
        entry.runtime_data.coordinator, "async_update_listeners"
    ) as notify:
        await _call(hass, "track_parcel", data)
        await _call(hass, "track_parcel", data)
    assert notify.call_count == 1


async def test_track_parcel_with_contents_needs_a_loaded_hub(hass):
    entry = await _setup(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "track_parcel",
            {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
        )


async def test_untrack_parcel_drops_the_contents(hass):
    entry = await _setup(hass, [API_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: API_CODE})

    assert _store(entry).get(API_CODE) is None
    assert entry.options[CONF_PARCELS] == []


async def test_untrack_parcel_skips_a_hub_that_is_not_loaded(hass):
    entry = await _setup(hass, [API_CODE])
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: API_CODE})

    assert entry.options[CONF_PARCELS] == []


async def test_untrack_on_an_unloaded_entry_forgets_the_contents(hass, hass_storage):
    entry = await _setup(hass, [API_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )
    key = STORE_KEY % entry.entry_id
    assert hass_storage[key]["data"]["by_code"] == {API_CODE: "Running shoes"}
    assert await hass.config_entries.async_unload(entry.entry_id)
    # Unloading drops the actions with the last entry; register them again.
    async_setup_services(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: API_CODE})

    assert entry.options[CONF_PARCELS] == []
    assert hass_storage[key]["data"]["by_code"] == {}

    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    with _polls():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    await _call(hass, "track_parcel", {CONF_TRACKING_CODE: API_CODE})

    assert _contents(entry, API_CODE) is None


async def test_a_stored_value_survives_a_restart_of_the_entry(hass, hass_storage):
    entry = await _setup(hass, [API_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )
    await _store(entry)._store.async_save(_store(entry)._data_to_save())

    assert await hass.config_entries.async_unload(entry.entry_id)
    with _polls():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert _contents(entry, API_CODE) == "Running shoes"


async def test_an_entry_without_a_store_file_sets_up_and_loads_empty(
    hass, hass_storage
):
    assert not [key for key in hass_storage if key.startswith(f"{DOMAIN}.contents.")]
    entry = await _setup(hass, [API_CODE])
    assert entry.state is ConfigEntryState.LOADED
    assert _contents(entry, API_CODE) is None


@pytest.mark.parametrize("kind", ["api", "informed_delivery"])
async def test_removing_the_entry_removes_its_store(hass, hass_storage, kind):
    if kind == "api":
        entry, code = await _setup(hass, [API_CODE]), API_CODE
    else:
        entry, code = await _setup_id(hass), ID_CODE
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: code, "contents": "Running shoes"},
    )
    store = _store(entry)
    await store._store.async_save(store._data_to_save())
    key = STORE_KEY % entry.entry_id
    assert key in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert key not in hass_storage


async def test_a_contents_change_alone_fires_no_event(hass):
    await _setup(hass, [API_CODE])
    events = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_status_changed", events.append)
    hass.bus.async_listen(f"{DOMAIN}_parcel_registered", events.append)
    hass.bus.async_listen(f"{DOMAIN}_parcel_delivered", events.append)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )

    assert events == []


# ---------------------------------------------------------------------------
# overlay on the coordinators
# ---------------------------------------------------------------------------


async def test_user_contents_is_keyed_on_the_requested_code(hass):
    """A payload carrying another number still finds the value stored for the code."""
    entry = await _setup(hass, [API_CODE])
    coordinator = entry.runtime_data.coordinator
    coordinator.contents_store.async_set(API_CODE, "Running shoes")

    with patch(API_GET, new=AsyncMock(return_value=await _api_payload(UNTRACKED))):
        data = await coordinator._async_update_data()

    assert data[0]["barcode"] == UNTRACKED
    assert data[0]["contents"] == "Running shoes"


async def test_user_contents_overlays_the_carrier_value(hass):
    entry = await _setup(hass, [API_CODE])
    coordinator = entry.runtime_data.coordinator
    real = module.normalize_parcel

    def carrier_text(raw, **kwargs):
        parcel = real(raw, **kwargs)
        parcel["contents"] = "Carrier text"
        return parcel

    with (
        patch.object(module, "normalize_parcel", side_effect=carrier_text),
        patch(API_GET, new=AsyncMock(return_value=await _api_payload(API_CODE))),
    ):
        assert (await coordinator._async_update_data())[0]["contents"] == (
            "Carrier text"
        )
        coordinator.contents_store.async_set(API_CODE, "Running shoes")
        assert (await coordinator._async_update_data())[0]["contents"] == (
            "Running shoes"
        )
        coordinator.contents_store.async_set(API_CODE, None)
        assert (await coordinator._async_update_data())[0]["contents"] == (
            "Carrier text"
        )


async def test_informed_delivery_overlay_covers_active_and_delivered(hass):
    entry = await _setup_id(hass)
    coordinator = entry.runtime_data.coordinator
    assert isinstance(coordinator, InformedDeliveryCoordinator)
    coordinator.contents_store.async_set(ID_CODE, "Running shoes")
    coordinator.contents_store.async_set(ID_DELIVERED_CODE, "Winter socks")

    with _polls():
        active = await coordinator._async_update_data()

    assert active[0]["contents"] == "Running shoes"
    assert coordinator.delivered[0]["contents"] == "Winter socks"


async def test_informed_delivery_row_without_a_code_gets_no_contents(hass):
    entry = await _setup_id(hass, [{"deliveryInfo": {"statusCategory": "In Transit"}}])
    parcel = entry.runtime_data.coordinator.data[0]
    assert parcel["barcode"] is None
    assert parcel["contents"] is None
    assert entry.runtime_data.coordinator.known_codes == frozenset()


async def test_known_codes_list_every_code_the_entry_holds(hass):
    api = await _setup(hass, [API_CODE])
    informed = await _setup_id(hass)

    assert api.runtime_data.coordinator.known_codes == {API_CODE}
    assert informed.runtime_data.coordinator.known_codes == {
        ID_CODE,
        ID_DELIVERED_CODE,
    }


async def test_informed_delivery_entries_take_contents_too(hass):
    informed = await _setup_id(hass)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ID_CODE, "contents": "Running shoes"},
    )

    assert _contents(informed, ID_CODE) == "Running shoes"


# ---------------------------------------------------------------------------
# several entries
# ---------------------------------------------------------------------------


async def test_update_contents_goes_to_the_entry_that_lists_the_code(hass):
    api = await _setup(hass, [API_CODE])
    informed = await _setup_id(hass)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )

    assert _store(api).get(API_CODE) == "Running shoes"
    assert _store(informed).get(API_CODE) is None


async def test_update_contents_goes_to_every_entry_that_lists_the_code(hass):
    api = await _setup(hass, [ID_CODE])
    informed = await _setup_id(hass)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ID_CODE, "contents": "Running shoes"},
    )

    assert _store(api).get(ID_CODE) == "Running shoes"
    assert _store(informed).get(ID_CODE) == "Running shoes"


async def test_update_contents_goes_to_every_informed_delivery_entry(hass):
    home = await _setup_id(hass)
    work = await _setup_id(hass)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ID_CODE, "contents": "Running shoes"},
    )

    assert _store(home).get(ID_CODE) == "Running shoes"
    assert _store(work).get(ID_CODE) == "Running shoes"


async def test_a_single_loaded_entry_is_targeted_directly(hass):
    informed = await _setup_id(hass)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: UNTRACKED, "contents": "Running shoes"},
    )

    assert _store(informed).get(UNTRACKED) == "Running shoes"


async def test_update_contents_with_several_entries_and_no_match_needs_an_entry(hass):
    api = await _setup(hass, [API_CODE])
    informed = await _setup_id(hass)

    with pytest.raises(ServiceValidationError) as error:
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: UNTRACKED, "contents": "Running shoes"},
        )

    assert error.value.translation_key == "update_contents_entry_required"
    assert _store(api).get(UNTRACKED) is None
    assert _store(informed).get(UNTRACKED) is None


async def test_entry_id_restricts_and_stores_an_unknown_code(hass):
    api = await _setup(hass, [API_CODE])
    informed = await _setup_id(hass)

    await _call(
        hass,
        "update_contents",
        {
            CONF_TRACKING_CODE: UNTRACKED,
            "contents": "Running shoes",
            "config_entry_id": informed.entry_id,
        },
    )
    await _call(
        hass,
        "update_contents",
        {
            CONF_TRACKING_CODE: API_CODE,
            "contents": "Winter socks",
            "config_entry_id": api.entry_id,
        },
    )

    assert _store(informed).get(UNTRACKED) == "Running shoes"
    assert _store(api).get(UNTRACKED) is None
    assert _store(api).get(API_CODE) == "Winter socks"
    assert _store(informed).get(API_CODE) is None


async def test_entry_id_must_name_a_loaded_entry(hass):
    await _setup(hass, [API_CODE])
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: API_CODE, "config_entry_id": "missing"},
        )


# ---------------------------------------------------------------------------
# service registration
# ---------------------------------------------------------------------------


async def test_informed_delivery_alone_registers_only_update_contents(hass):
    informed = await _setup_id(hass)

    assert hass.services.has_service(DOMAIN, "update_contents")
    assert not hass.services.has_service(DOMAIN, "track_parcel")
    assert not hass.services.has_service(DOMAIN, "untrack_parcel")

    assert await hass.config_entries.async_unload(informed.entry_id)
    assert not hass.services.has_service(DOMAIN, "update_contents")


async def test_unloading_one_entry_keeps_the_services_the_others_need(hass):
    api = await _setup(hass, [API_CODE])
    informed = await _setup_id(hass)
    assert hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(api.entry_id)
    assert hass.services.has_service(DOMAIN, "update_contents")
    assert not hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(informed.entry_id)
    assert not hass.services.has_service(DOMAIN, "update_contents")


async def test_unloading_informed_delivery_keeps_the_hub_services(hass):
    await _setup(hass, [API_CODE])
    informed = await _setup_id(hass)

    assert await hass.config_entries.async_unload(informed.entry_id)

    assert hass.services.has_service(DOMAIN, "track_parcel")
    assert hass.services.has_service(DOMAIN, "update_contents")


async def test_an_api_entry_after_informed_delivery_registers_the_hub_services(hass):
    await _setup_id(hass)
    await _setup(hass, [API_CODE])

    assert hass.services.has_service(DOMAIN, "track_parcel")
    assert hass.services.has_service(DOMAIN, "untrack_parcel")


# ---------------------------------------------------------------------------
# a contents change never polls USPS
# ---------------------------------------------------------------------------


@contextmanager
def _no_poll():
    """Fail the test when anything asks USPS for data."""
    with (
        patch.object(USPSCoordinator, "async_request_refresh", AsyncMock()) as api_r,
        patch.object(
            InformedDeliveryCoordinator, "async_request_refresh", AsyncMock()
        ) as id_r,
        patch(API_GET, new=AsyncMock()) as api_get,
        patch(ID_PACKAGES, new=AsyncMock()) as packages,
        patch(ID_MAIL, new=AsyncMock()) as mail,
    ):
        yield
        for mock in (api_r, id_r, api_get, packages, mail):
            assert mock.await_count == 0


async def _quiet_call(hass, service, data):
    with _no_poll():
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
        await hass.async_block_till_done()


async def test_update_contents_does_not_poll_an_api_entry(hass):
    entry = await _setup(hass, [API_CODE])
    await _quiet_call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )
    assert _contents(entry, API_CODE) == "Running shoes"


async def test_update_contents_does_not_poll_an_informed_delivery_entry(hass):
    entry = await _setup_id(hass)
    await _quiet_call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ID_CODE, "contents": "Running shoes"},
    )
    assert _contents(entry, ID_CODE) == "Running shoes"


async def test_track_parcel_does_not_poll_for_a_tracked_code(hass):
    entry = await _setup(hass, [API_CODE])
    await _quiet_call(
        hass,
        "track_parcel",
        {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"},
    )
    assert _contents(entry, API_CODE) == "Running shoes"


async def test_clearing_a_code_no_entry_lists_notifies_nobody(hass):
    api = await _setup(hass, [API_CODE])
    informed = await _setup_id(hass)
    with (
        patch.object(api.runtime_data.coordinator, "async_update_listeners") as one,
        patch.object(
            informed.runtime_data.coordinator, "async_update_listeners"
        ) as two,
    ):
        await _quiet_call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: UNTRACKED, "config_entry_id": api.entry_id},
        )
    assert one.call_count == 0
    assert two.call_count == 0


async def test_each_real_change_notifies_once(hass):
    informed = await _setup_id(hass)
    with patch.object(
        informed.runtime_data.coordinator, "async_update_listeners"
    ) as notify:
        shoes = {CONF_TRACKING_CODE: ID_CODE, "contents": "Running shoes"}
        await _quiet_call(hass, "update_contents", shoes)
        assert notify.call_count == 1
        await _quiet_call(hass, "update_contents", shoes)
        assert notify.call_count == 1
        await _quiet_call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: ID_CODE, "contents": "Winter socks"},
        )
        assert notify.call_count == 2
        await _quiet_call(hass, "update_contents", {CONF_TRACKING_CODE: ID_CODE})
        assert notify.call_count == 3
        await _quiet_call(hass, "update_contents", {CONF_TRACKING_CODE: ID_CODE})
        assert notify.call_count == 3


async def test_two_entries_listing_the_code_are_both_reapplied_without_a_poll(hass):
    api = await _setup(hass, [ID_CODE])
    informed = await _setup_id(hass)
    await _quiet_call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ID_CODE, "contents": "Running shoes"},
    )
    assert _contents(api, ID_CODE) == "Running shoes"
    assert _contents(informed, ID_CODE) == "Running shoes"


async def test_reapply_reaches_delivered_parcels(hass):
    entry = await _setup_id(hass)
    coordinator = entry.runtime_data.coordinator
    await _quiet_call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ID_DELIVERED_CODE, "contents": "Winter socks"},
    )
    assert coordinator.delivered[0]["contents"] == "Winter socks"
    await _quiet_call(hass, "update_contents", {CONF_TRACKING_CODE: ID_DELIVERED_CODE})
    assert coordinator.delivered[0]["contents"] is None


async def test_api_reapply_reaches_delivered_parcels(hass):
    entry = await _setup(hass, [API_CODE])
    coordinator = entry.runtime_data.coordinator
    delivered = {"barcode": API_CODE, "contents": None, "delivered": True}
    coordinator.delivered = [delivered]
    coordinator._parcel_codes[id(delivered)] = API_CODE
    coordinator.contents_store.async_set(API_CODE, "Winter socks")

    coordinator.async_reapply_contents()

    assert coordinator.delivered[0]["contents"] == "Winter socks"


async def test_a_barcode_less_parcel_keeps_its_contents_after_reapply_and_a_poll(
    hass,
):
    entry = await _setup(hass, [API_CODE])
    coordinator = entry.runtime_data.coordinator
    coordinator.contents_store.async_set(API_CODE, "Running shoes")

    with patch(API_GET, new=AsyncMock(return_value={"trackingNumber": ""})):
        coordinator.data = await coordinator._async_update_data()
        assert not coordinator.data[0]["barcode"]
        assert coordinator.data[0]["contents"] == "Running shoes"
        coordinator.async_reapply_contents()
        assert coordinator.data[0]["contents"] == "Running shoes"
        coordinator.data = await coordinator._async_update_data()
        assert coordinator.data[0]["contents"] == "Running shoes"


async def test_a_response_with_another_barcode_keeps_the_text_after_reapply(hass):
    entry = await _setup(hass, [API_CODE])
    coordinator = entry.runtime_data.coordinator
    coordinator.contents_store.async_set(API_CODE, "Running shoes")

    with patch(API_GET, new=AsyncMock(return_value=await _api_payload(UNTRACKED))):
        coordinator.data = await coordinator._async_update_data()

    assert coordinator.data[0]["barcode"] == UNTRACKED
    coordinator.async_reapply_contents()
    assert coordinator.data[0]["contents"] == "Running shoes"


async def test_informed_delivery_reapply_keeps_a_code_less_row_untouched(hass):
    entry = await _setup_id(hass, [{"deliveryInfo": {"statusCategory": "In Transit"}}])
    coordinator = entry.runtime_data.coordinator
    coordinator.async_reapply_contents()
    assert coordinator.data[0]["contents"] is None


async def test_each_real_change_notifies_once_on_an_api_entry(hass):
    entry = await _setup(hass, [API_CODE])
    with patch.object(
        entry.runtime_data.coordinator, "async_update_listeners"
    ) as notify:
        shoes = {CONF_TRACKING_CODE: API_CODE, "contents": "Running shoes"}
        await _quiet_call(hass, "update_contents", shoes)
        assert notify.call_count == 1
        await _quiet_call(hass, "update_contents", shoes)
        assert notify.call_count == 1
        await _quiet_call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: API_CODE, "contents": "Winter socks"},
        )
        assert notify.call_count == 2
        await _quiet_call(hass, "update_contents", {CONF_TRACKING_CODE: API_CODE})
        assert notify.call_count == 3
        await _quiet_call(hass, "update_contents", {CONF_TRACKING_CODE: API_CODE})
        assert notify.call_count == 3


async def _contents_change_on_list_sensor(hass, entry, code, kind):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{kind}_parcels"
    )
    changes = []
    async_track_state_change_event(hass, entity_id, changes.append)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: code, "contents": "Running shoes"},
    )

    assert len(changes) == 1
    assert changes[0].data["old_state"].attributes["parcels"][0]["contents"] is None
    assert (
        changes[0].data["new_state"].attributes["parcels"][0]["contents"]
        == "Running shoes"
    )


async def test_a_contents_change_reaches_the_api_list_sensor(hass):
    """The sensor publishes the parcel dicts themselves, so they must be new."""
    entry = await _setup(hass, [API_CODE])
    await _contents_change_on_list_sensor(hass, entry, API_CODE, "incoming")


async def test_a_contents_change_reaches_the_informed_delivery_list_sensor(hass):
    entry = await _setup_id(hass)
    await _contents_change_on_list_sensor(hass, entry, ID_CODE, "incoming")
