"""
Support for ventilation controlled by BMR HC64.
"""
from typing import Any, Dict, List, Optional

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import BmrCoordinator, BmrEntity
from .client import BmrVentilationProgram
from .const import CONF_DATA_COORDINATOR, DOMAIN

# one service call at a time, changing the mode is a read-modify-write of the controller settings and the stored schedule
PARALLEL_UPDATES = 1

PRESET_AUTO = "Auto"
PRESET_CO2 = "CO2"


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the fan platform."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id][CONF_DATA_COORDINATOR]
    if (coordinator.data or {}).get("ventilation_settings"):
        async_add_entities([BmrFan(coordinator, Store(hass, 1, f"bmr_ventilation_{config_entry.entry_id}"))])


class BmrFan(FanEntity, BmrEntity):
    """Ventilation unit.

    The controller can't be told to run at a given power, it only follows the program assigned to each day of the week
    (or the CO2 sensor). So a change from HA assigns one program to the whole week, and the original assignment is
    stored to be put back by the Auto preset. Power is set with the programs that run at one power all day.
    """

    _attr_name = "Ventilation"
    _attr_icon = "mdi:hvac"

    def __init__(self, coordinator: BmrCoordinator, store: Store) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.unique_id}-ventilation-fan"
        self._store = store
        # {"auto": mode to go back to, "override": mode set from HA}
        self._saved: Optional[Dict[str, str]] = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._saved = await self._store.async_load()

    @property
    def _mode(self) -> str:
        return self.coordinator.data["ventilation_settings"]["mode"]

    @property
    def _programs(self) -> List[BmrVentilationProgram]:
        return self.coordinator.data["ventilation_programs"]

    def _is_override(self, mode: str) -> bool:
        """False also after somebody changed the assignment on the controller - that is the new Auto then."""
        return self._saved is not None and self._saved["override"] == mode

    def _constant_power(self, mode: str) -> Optional[int]:
        """Power in % if today's program runs at one power all day."""
        if mode[0] == "1":
            return None
        day = dt_util.now().weekday()
        program_id = int(mode[1 + 2 * day:3 + 2 * day])
        return next((p["constant_power"] for p in self._programs if p["id"] == program_id), None)

    def _program_for_power(self, percentage: int) -> Optional[BmrVentilationProgram]:
        """Program with the nearest power, 0 % only when asked for exactly."""
        programs = [p for p in self._programs
                    if p["constant_power"] is not None and (p["constant_power"] == 0) == (percentage == 0)]
        return min(programs, key=lambda p: abs(p["constant_power"] - percentage), default=None)

    @property
    def available(self) -> bool:
        return super().available and bool((self.coordinator.data or {}).get("ventilation_settings"))

    @property
    def supported_features(self) -> FanEntityFeature:
        features = FanEntityFeature.PRESET_MODE | FanEntityFeature.TURN_ON
        if self.available and self._program_for_power(100):
            features |= FanEntityFeature.SET_SPEED
        if self.available and self._program_for_power(0):
            features |= FanEntityFeature.TURN_OFF
        return features

    @property
    def speed_count(self) -> int:
        if not self.available:
            return 1
        return len({p["constant_power"] for p in self._programs if p["constant_power"]}) or 1

    @property
    def percentage(self) -> Optional[int]:
        """Power that is set, or the current one if it changes during the day."""
        if not self.available:
            return None
        power = self._constant_power(self._mode)
        return power if power is not None else (self.coordinator.data.get("ventilation") or {}).get("power")

    @property
    def is_on(self) -> Optional[bool]:
        """Off only if switched off for the whole day, not in the pauses of a program."""
        return self._constant_power(self._mode) != 0 if self.available else None

    @property
    def preset_modes(self) -> List[str]:
        if not self.available:
            return [PRESET_AUTO]
        co2 = [PRESET_CO2] if self.coordinator.data["ventilation_settings"]["co2_sensors"] else []
        return list(dict.fromkeys([PRESET_AUTO, *co2, *(p["name"] for p in self._programs if p["name"])]))

    @property
    def preset_mode(self) -> Optional[str]:
        if not self.available:
            return None
        if not self._is_override(self._mode):
            return PRESET_AUTO
        if self._mode[0] == "1":
            return PRESET_CO2
        return next((p["name"] for p in self._programs if p["id"] == int(self._mode[1:3])), None)

    async def _override(self, program_id: Optional[int]) -> None:
        """Follow the program all week, None = follow the CO2 sensor."""
        current = await self._read_mode()
        auto = self._saved["auto"] if self._is_override(current) else current
        mode = "1" + current[1:] if program_id is None else "0" + f"{program_id:02d}" * 7
        await self._write_mode(mode, {"auto": auto, "override": mode})

    async def _back_to_auto(self) -> None:
        current = await self._read_mode()
        await self._write_mode(self._saved["auto"] if self._is_override(current) else current, None)

    async def _read_mode(self) -> str:
        """Fresh value, the coordinator data may be a minute old."""
        try:
            settings = await self.coordinator.client.getVentilationSettings()
        except Exception as err:
            raise HomeAssistantError(f"Cannot read the ventilation settings: {err}") from err
        if settings is None:
            raise HomeAssistantError("Ventilation is switched off in the controller")
        return settings["mode"]

    async def _write_mode(self, mode: str, saved: Optional[Dict[str, str]]) -> None:
        try:
            await self.coordinator.client.setVentilationMode(mode)
        except Exception as err:
            raise HomeAssistantError(f"Cannot change the ventilation: {err}") from err
        self._saved = saved
        await self._store.async_save(saved)
        self.coordinator.data["ventilation_settings"]["mode"] = mode
        self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode == PRESET_AUTO:
            await self._back_to_auto()
        elif preset_mode == PRESET_CO2:
            await self._override(None)
        else:
            await self._override(next(p["id"] for p in self._programs if p["name"] == preset_mode))

    async def async_set_percentage(self, percentage: int) -> None:
        program = self._program_for_power(percentage)
        if program is None:
            raise HomeAssistantError(f"The controller has no all-day ventilation program to set {percentage} %")
        await self._override(program["id"])

    async def async_turn_on(self, percentage: Optional[int] = None, preset_mode: Optional[str] = None,
                            **kwargs: Any) -> None:
        if preset_mode is not None:
            await self.async_set_preset_mode(preset_mode)
        elif percentage is not None:
            await self.async_set_percentage(percentage)
        elif not self.is_on:
            await self._back_to_auto()
            if not self.is_on:  # switched off on the controller, not from HA
                await self.async_set_percentage(1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_percentage(0)
