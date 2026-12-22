"""
Support for ventilation controlled by BMR HC64.
"""
import asyncio
import logging
from contextlib import suppress
from typing import Any, Dict, List, Optional

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import BmrCoordinator, BmrEntity
from .client import BmrVentilationProgram, is_valid_ventilation_program
from .const import CONF_DATA_COORDINATOR, CONF_VENTILATION_PROGRAM, DOMAIN

_LOGGER = logging.getLogger(__name__)

PRESET_AUTO = "Auto"
PRESET_CO2 = "CO2"

BORROWED_NAME = "HA"  # name of the program while it is overwritten by HA
DEFAULT_POWER = 30  # %, for turning on when nothing else says how much


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the fan platform."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id][CONF_DATA_COORDINATOR]
    program_id = config_entry.options.get(CONF_VENTILATION_PROGRAM)
    added = False

    @callback
    def add_when_loaded() -> None:
        """The settings may fail to load at startup, so wait for the first update that has them."""
        nonlocal added
        if added or not (coordinator.data or {}).get("ventilation_settings"):
            return
        added = True
        async_add_entities([BmrFan(
            coordinator,
            Store(hass, 1, f"bmr_ventilation_{config_entry.entry_id}"),
            None if program_id is None else int(program_id),
        )])

    config_entry.async_on_unload(coordinator.async_add_listener(add_when_loaded))
    add_when_loaded()


class BmrFan(FanEntity, BmrEntity):
    """Ventilation unit.

    The controller can't be told to run at a given power, it only follows the program assigned to each day of the week
    (or the CO2 sensor). So a change from HA assigns one program to the whole week, and the original assignment is
    stored to be put back by the Auto preset. Power is set with the programs that run at one power all day, or by
    overwriting the program chosen in the options ("borrowed" here), whose original content is put back as well.
    """

    _attr_name = "Ventilation"
    _attr_icon = "mdi:hvac"

    def __init__(self, coordinator: BmrCoordinator, store: Store, own_program: Optional[int]) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.unique_id}-ventilation-fan"
        self._store = store
        self._own_program = own_program  # ID of the program that HA may overwrite
        # "auto": mode to go back to, "override": mode set from HA,
        # "borrowed": {"id", "original"} of the program that is overwritten right now
        self._saved: Dict[str, Any] = {}
        # changes are a read-modify-write of the controller settings and of _saved
        self._lock = asyncio.Lock()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._saved = await self._store.async_load() or {}

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._saved.get("override") or self._saved.get("borrowed"):
            if self.available and not self._is_override(self._mode):
                self.hass.async_create_task(self._end_override())
        super()._handle_coordinator_update()

    async def _end_override(self) -> None:
        """The assignment was changed on the controller, which ends the override: put back the borrowed program too."""
        async with self._lock:
            try:
                # check again, the update may have been loaded in the middle of a change from HA
                if self._is_override(await self._read_mode()):
                    return
                await self._return_program()
                await self._save(auto=None, override=None)
            except HomeAssistantError as err:
                _LOGGER.warning("Will try again to put back the ventilation program: %s", err)
                return
            self.async_write_ha_state()

    async def _save(self, **changes: Any) -> None:
        self._saved = {**self._saved, **changes}
        await self._store.async_save(self._saved)

    @property
    def _mode(self) -> str:
        return self.coordinator.data["ventilation_settings"]["mode"]

    @property
    def _programs(self) -> List[BmrVentilationProgram]:
        return self.coordinator.data["ventilation_programs"]

    def _is_override(self, mode: str) -> bool:
        """False also after somebody changed the assignment on the controller - that is the new Auto then."""
        return self._saved.get("override") == mode

    @property
    def _names(self) -> Dict[int, str]:
        """Program names, the original one for the borrowed program."""
        names = {p["id"]: p["name"] for p in self._programs}
        if borrowed := self._saved.get("borrowed"):
            names[borrowed["id"]] = borrowed["original"][:13].strip()
        return names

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
        if self.available and (self._own_program is not None or self._program_for_power(100)):
            features |= FanEntityFeature.SET_SPEED
        if self.available and (self._own_program is not None or self._program_for_power(0)):
            features |= FanEntityFeature.TURN_OFF
        return features

    @property
    def speed_count(self) -> int:
        if not self.available:
            return 1
        if self._own_program is not None:
            return 100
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
        return list(dict.fromkeys([PRESET_AUTO, *co2, *filter(None, self._names.values())]))

    @property
    def preset_mode(self) -> Optional[str]:
        if not self.available:
            return None
        if not self._is_override(self._mode):
            return PRESET_AUTO
        if self._mode[0] == "1":
            return PRESET_CO2
        program_id = int(self._mode[1:3])
        borrowed = self._saved.get("borrowed")
        if borrowed and borrowed["id"] == program_id:
            return None  # runs at the power set from HA
        return self._names.get(program_id)

    async def _override(self, program_id: Optional[int]) -> None:
        """Follow the program all week, None = follow the CO2 sensor."""
        current = await self._read_mode()
        auto = self._saved["auto"] if self._is_override(current) else current
        mode = "1" + current[1:] if program_id is None else "0" + f"{program_id:02d}" * 7
        await self._write_mode(mode)
        await self._save(auto=auto, override=mode)
        self.async_write_ha_state()

    async def _back_to_auto(self) -> None:
        current = await self._read_mode()
        await self._write_mode(self._saved["auto"] if self._is_override(current) else current)
        await self._save(auto=None, override=None)
        self.async_write_ha_state()

    async def _read_mode(self) -> str:
        """Fresh value, the coordinator data may be a minute old."""
        try:
            settings = await self.coordinator.client.getVentilationSettings()
        except Exception as err:
            raise HomeAssistantError(f"Cannot read the ventilation settings: {err}") from err
        if settings is None:
            raise HomeAssistantError("Ventilation is switched off in the controller")
        return settings["mode"]

    async def _write_mode(self, mode: str) -> None:
        try:
            await self.coordinator.client.setVentilationMode(mode)
        except Exception as err:
            raise HomeAssistantError(f"Cannot change the ventilation: {err}") from err
        self.coordinator.data["ventilation_settings"]["mode"] = mode

    async def _read_program(self, program_id: int) -> str:
        try:
            return await self.coordinator.client.getVentilationProgram(program_id)
        except Exception as err:
            raise HomeAssistantError(f"Cannot read the ventilation program: {err}") from err

    async def _write_program(self, program_id: int, text: str) -> None:
        try:
            await self.coordinator.client.setVentilationProgram(program_id, text)
            self.coordinator.data["ventilation_programs"] = await self.coordinator.client.getVentilationPrograms()
        except Exception as err:
            raise HomeAssistantError(f"Cannot change the ventilation program: {err}") from err

    async def _borrow_program(self, program_id: int) -> None:
        """Store the content of the program before it is overwritten."""
        original = await self._read_program(program_id)
        if not is_valid_ventilation_program(original):
            raise HomeAssistantError(f"Program {original[:13].strip()} can't be overwritten safely, choose another one")
        await self._save(borrowed={"id": program_id, "original": original})

    async def _return_program(self) -> None:
        """Put back the original content of the borrowed program, if there is any."""
        borrowed = self._saved.get("borrowed")
        if not borrowed:
            return
        # anything with another name is not from HA: never overwritten, or already edited on the controller
        if (await self._read_program(borrowed["id"]))[:13].strip() == BORROWED_NAME:
            await self._write_program(borrowed["id"], borrowed["original"])
        await self._save(borrowed=None)

    async def _run_own_program(self, percentage: int) -> None:
        program_id = self._own_program
        borrowed = self._saved.get("borrowed")
        if borrowed and borrowed["id"] != program_id:  # another program was chosen in the options meanwhile
            await self._return_program()
            borrowed = None
        if not borrowed:
            await self._borrow_program(program_id)
        try:
            await self._write_program(program_id, f"{BORROWED_NAME:13}00:00{percentage:03d}2359")
            await self._override(program_id)
        except HomeAssistantError:
            if not borrowed:  # the program may be used by the weekly schedule, don't leave it overwritten
                with suppress(HomeAssistantError):
                    await self._return_program()
            raise

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        async with self._lock:
            await self._set_preset_mode(preset_mode)

    async def async_set_percentage(self, percentage: int) -> None:
        async with self._lock:
            await self._set_percentage(percentage)

    async def _set_preset_mode(self, preset_mode: str) -> None:
        await self._return_program()
        if preset_mode == PRESET_AUTO:
            await self._back_to_auto()
        elif preset_mode == PRESET_CO2:
            await self._override(None)
        else:
            await self._override(next(i for i, name in self._names.items() if name == preset_mode))

    async def _set_percentage(self, percentage: int) -> None:
        if self._own_program is not None:
            await self._run_own_program(percentage)
            return
        await self._return_program()
        program = self._program_for_power(percentage)
        if program is None:
            raise HomeAssistantError(f"The controller has no all-day ventilation program to set {percentage} %")
        await self._override(program["id"])

    async def async_turn_on(self, percentage: Optional[int] = None, preset_mode: Optional[str] = None,
                            **kwargs: Any) -> None:
        async with self._lock:
            if preset_mode is not None:
                await self._set_preset_mode(preset_mode)
            elif percentage is not None:
                await self._set_percentage(percentage)
            elif not self.is_on:
                await self._set_preset_mode(PRESET_AUTO)
                if not self.is_on:  # switched off on the controller, not from HA
                    await self._set_percentage(DEFAULT_POWER)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_percentage(0)
