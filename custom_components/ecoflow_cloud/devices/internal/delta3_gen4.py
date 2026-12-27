"""EcoFlow DELTA 3000 Gen 4 device implementation.

The Gen 4 is the 2026 generation of the DELTA 3 line (3072 Wh, 3600 W,
16S LiFePO4). Its cloud telemetry only sends the BMS heartbeat and CMS
heartbeat protobuf messages. The classic DELTA 3 additionally sends
Display/Runtime property uploads (cmdFunc 254 / cmdId 21+22), which the
parent DELTA_3 mapping reads for most entities (``bms_batt_soc``,
``pow_get_ac_in``, ``flow_info_*``, ...). Because the Gen 4 never sends
those, the parent mapping finds none of its keys and every entity stays
unknown.

Instead the Gen 4 reports the same physical quantities under the raw
heartbeat field names (``soc``, ``design_cap``, ``input_watts``, ...) and
reports the CMS state nested inside the CMS heartbeat message
(``msg32_2_1_cms_batt_soc``, ``msg32_2_1_cms_max_chg_soc``, ...).

This class aliases those keys onto the names the DELTA 3 entities expect,
so the inherited sensors/numbers/switches/selects work unchanged. Set
commands use the same Delta3SetCommand protobuf (254/17) as the classic
DELTA 3.

Because the Gen 4 telemetry is still being mapped out, this class also
forces the raw MQTT frame capture on, regardless of the entry's
diagnostic-mode option: the bounded per-topic FIFOs keep the raw payload
of every set/get/get_reply/status message in memory, so a diagnostics
download always contains the raw protocol data.

The classic DELTA 3 only triggers a "get all" request when the config
entry is set up, so the device's reply (the one exchange that could
carry converter-side values) is easy to miss. This class therefore adds
a diagnostic button ("Capture raw frames") that resends the "get all"
request on demand: press it, wait a few seconds, then download
diagnostics to capture the raw request/reply pair.

Notes on fields that cannot be fed over the cloud (verified against the
device's actual heartbeats): the Gen 4 has no PV input, so Total In Power
is derived from AC In Power; solar in power/current, AC line voltages and
the per-port USB/DC 12 V outputs are converter-side readings that only
exist on the LAN protocol, so those entities intentionally stay at their
defaults. The BMS heartbeat's ``chg_dsg_state`` already uses the
0=idle / 1=discharging / 2=charging encoding the Delta3 charging-state
entity expects, and the remain-time sentinels the firmware emits while
not in that mode (e.g. 8382/64800) are clamped to 0 by the remain sensor's
5000-minute cap.

The classic DELTA 3 keeps seven of its entities hidden by default (the
capacity pair trio, pack/cell voltages, max cell temp) because the
classic cloud uploads rarely fill them. The Gen 4 heartbeats always do
(via the aliases above), so this class re-enables them.
"""

import logging
from typing import Any, override

from homeassistant.components.button import ButtonEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.entity import EntityCategory

from custom_components.ecoflow_cloud.api import EcoflowApiClient
from custom_components.ecoflow_cloud.device_data import DeviceData
from custom_components.ecoflow_cloud.devices import EcoflowDeviceInfo
from custom_components.ecoflow_cloud.devices.data_holder import PreparedData
from custom_components.ecoflow_cloud.devices.internal.delta3 import Delta3
from custom_components.ecoflow_cloud.entities import EcoFlowAbstractEntity

_LOGGER = logging.getLogger(__name__)


class Gen4RawCaptureButton(ButtonEntity, EcoFlowAbstractEntity):
    """Sends the "get all" request on demand.

    The classic DELTA 3 only sends that request while the config entry is
    being set up, so the device's reply — the one cloud exchange that
    could carry more than BMS/CMS data — is easy to miss. Pressing this
    button resends it; the request and the reply both land in the
    bounded raw-capture FIFOs, and a diagnostics download taken a few
    seconds later contains the raw protocol exchange.
    """

    def __init__(self, client: EcoflowApiClient, device):
        super().__init__(client, device, "Capture raw frames", "gen4.raw-capture")
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    async def async_press(self) -> None:
        await self._client.quota_all(self._device.device_info.sn)


class Delta3000Gen4(Delta3):
    """EcoFlow DELTA 3000 Gen 4."""

    @override
    def __init__(self, device_info: EcoflowDeviceInfo, device_data: DeviceData):
        super().__init__(device_info, device_data)
        # Raw-frame capture is off by default and can be persisted off in
        # the config entry (entries created before this class existed).
        # Force it on for this development type: the per-topic FIFOs are
        # bounded (20 messages) and only keep in-memory dicts, so the cost
        # is negligible, and a diagnostics download always contains the
        # raw MQTT payload — including the "get all" reply — even when
        # the entry's diagnostic-mode option says off.
        # ``_EcoflowDataHolder__collect_raw`` is the name-mangled private
        # attribute of EcoflowDataHolder.
        self.data._EcoflowDataHolder__collect_raw = True  # type: ignore[attr-defined]  # pylint: disable=protected-access  # pyright: ignore[reportAttributeAccessIssue]

    # Target keys read by the DELTA 3 entity mapping, mapped onto the raw
    # heartbeat keys the Gen 4 actually reports. Only the first source that
    # is present is used, and an already-populated target is never
    # overwritten, so if the firmware ever starts sending Display/Runtime
    # uploads in the future those win over the heartbeat-derived aliases.
    _GEN4_ALIASES: dict[str, tuple[str, ...]] = {
        "bms_batt_soc": ("f32_show_soc", "act_soc", "soc"),
        "bms_batt_soh": ("real_soh", "calendar_soh", "cycle_soh", "soh"),
        "bms_design_cap": ("design_cap",),
        "bms_full_cap": ("full_cap",),
        "bms_remain_cap": ("remain_cap",),
        "bms_batt_vol": ("vol",),
        "bms_min_cell_vol": ("min_cell_vol",),
        "bms_max_cell_vol": ("max_cell_vol",),
        "bms_min_cell_temp": ("min_cell_temp",),
        "bms_max_cell_temp": ("max_cell_temp",),
        "bms_chg_dsg_state": ("chg_dsg_state",),
        "bms_chg_rem_time": ("remain_time",),
        "bms_dsg_rem_time": ("msg32_2_1_cms_dsg_rem_time",),
        "cms_batt_soc": ("msg32_2_1_cms_batt_soc",),
        "cms_chg_rem_time": ("msg32_2_1_cms_chg_rem_time",),
        "cms_max_chg_soc": ("msg32_2_1_cms_max_chg_soc",),
        "cms_min_dsg_soc": ("msg32_2_1_cms_min_dsg_soc",),
        "pow_get_ac_in": ("input_watts",),
        # Total In Power: the Gen 4 has no PV input, so the sum is the AC
        # input alone (aliasing pow_get_ac_in too would double-count if a
        # future firmware ever reports PV separately).
        "pow_in_sum_w": ("input_watts",),
        "pow_out_sum_w": ("output_watts",),
        "pow_get_ac_out": ("output_watts",),
        # Power-stage heatsink temperatures (MOS FET NTCs) are the closest
        # heartbeat equivalent of the PCS temperature uploads.
        "temp_pcs_dc": ("max_mos_temp",),
        "temp_pcs_ac": ("max_mos_temp",),
        # CMS "oil off" threshold = the backup-reserve SOC the app shows.
        "energy_backup_start_soc": ("msg32_2_1_cms_oil_off_soc",),
    }

    def _apply_gen4_aliases(self, flat: dict[str, Any]) -> None:
        for target, sources in self._GEN4_ALIASES.items():
            if target in flat:
                continue
            for src in sources:
                if src in flat:
                    flat[target] = flat[src]
                    break

    @override
    def _prepare_data(self, raw_data: bytes) -> dict[str, Any]:
        result = super()._prepare_data(raw_data)
        if isinstance(result, dict) and isinstance(result.get("params"), dict):
            self._apply_gen4_aliases(result["params"])
        return result

    # Hidden by default in the classic DELTA 3 (its cloud uploads rarely
    # fill them); the Gen 4 heartbeats always do, so show them.
    _GEN4_VISIBLE_KEYS = frozenset(
        {
            "bms_design_cap",
            "bms_full_cap",
            "bms_remain_cap",
            "bms_batt_vol",
            "bms_min_cell_vol",
            "bms_max_cell_vol",
            "bms_max_cell_temp",
        }
    )

    @override
    def sensors(self, client: EcoflowApiClient) -> list[SensorEntity]:
        sensors = super().sensors(client)
        for sensor in sensors:
            if getattr(sensor, "mqtt_key", None) in self._GEN4_VISIBLE_KEYS:
                sensor._attr_entity_registry_enabled_default = True
        return sensors

    @override
    def buttons(self, client: EcoflowApiClient) -> list[ButtonEntity]:
        return [Gen4RawCaptureButton(client, self)]

    @override
    def _prepare_data_get_reply_topic(self, raw_data: bytes) -> PreparedData:
        # The get_reply snapshot (the "get all" reply the device sends at
        # setup) bypasses _prepare_data and is flattened separately, so the
        # aliases must be applied here as well.
        prepared = super()._prepare_data_get_reply_topic(raw_data)
        if isinstance(prepared.params, dict) and isinstance(prepared.params.get("params"), dict):
            self._apply_gen4_aliases(prepared.params["params"])
        return prepared
