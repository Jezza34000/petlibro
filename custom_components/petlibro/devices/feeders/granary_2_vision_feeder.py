"""Granary 2 Vision (PLAF205) standalone feeder device."""
from __future__ import annotations

import ast
from datetime import date, datetime, time, timedelta
from logging import getLogger
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from homeassistant.util import dt as dt_util

from ...exceptions import PetLibroAPIError
from ..device import Device

_LOGGER = getLogger(__name__)

_DEFAULT_PLAF205_MAX_GRAIN_OUT = 10
_DEFAULT_GRAMS_PER_PORTION = 10.0

_CAMERA_SETTING_DEFAULTS: dict[str, Any] = {
    "afterManualFeedingTime": 1,
    "automaticRecording": 1,
    "beforeFeedingPlanTime": 1,
    "cameraAgingType": 1,
    "cameraSwitch": True,
    "enableVideoAfterManualFeeding": False,
    "enableVideoStartFeedingPlan": False,
    "feedingVideoSwitch": False,
    "nightVision": "AUTOMATIC",
    "nightVisionMode": "AUTO_BLACK_WHITE",
    "resolution": "P1080",
    "videoRecordAgingType": 1,
    "videoRecordMode": "CONTINUOUS",
    "videoRecordSwitch": False,
    "cloudVideoRecordAgingType": 1,
    "cloudVideoRecordMode": "CONTINUOUS",
    "cloudVideoRecordSwitch": False,
    "videoWatermarkSwitch": True,
}

_CAMERA_OPTIONAL_KEYS: tuple[str, ...] = (
    "cameraStartTime",
    "cameraEndTime",
    "videoRecordStartTime",
    "videoRecordEndTime",
    "cloudVideoRecordStartTime",
    "cloudVideoRecordEndTime",
)

_DETECTION_SETTING_KEYS: tuple[str, ...] = (
    "motionDetectionSwitch",
    "motionDetectionAgingType",
    "motionDetectionStartTime",
    "motionDetectionEndTime",
    "motionDetectionSensitivity",
    "motionDetectionRange",
    "motionSensitivityLevel",
    "soundDetectionSwitch",
    "soundDetectionAgingType",
    "soundDetectionStartTime",
    "soundDetectionEndTime",
    "soundDetectionSensitivity",
    "petDetectionSwitch",
    "petDetectionSensitivity",
    "enableHumanDetection",
)

_PC_CAMERA_SETTING_DEFAULTS: dict[str, Any] = {
    "cameraAgingType": 1,
    "cameraEndTime": None,
    "cameraStartTime": None,
    "cameraSwitch": True,
    "nightVision": "AUTOMATIC",
    "nightVisionMode": "AUTO_BLACK_WHITE",
    "nightVisionFullColorEnhance": False,
    "enableFillLight": False,
    "enableAudioRecording": True,
    "detThreshold": None,
    "reidThreshold": None,
    "motionSensitivityLevel": None,
    "petDetectionSwitch": False,
    "soundDetectionAgingType": 1,
    "soundDetectionEndTime": None,
    "soundDetectionStartTime": None,
    "soundDetectionSwitch": False,
    "videoWatermarkSwitch": True,
    "enableMotionTracking": False,
    "enableReverseCamera": False,
    "enableHumanDetection": None,
    "humanSensitivityLevel": None,
    "enableAiAssistant": False,
    "enableHumanBlur": None,
}

_AI_THRESHOLD_LEVEL_TO_OPTION: dict[str, str] = {
    "2": "low",
    "1": "middle",
    "0": "high",
}

_AI_THRESHOLD_OPTION_TO_LEVEL: dict[str, str] = {
    "low": "2",
    "lowest": "2",
    "2": "2",
    "middle": "1",
    "medium": "1",
    "1": "1",
    "high": "0",
    "highest": "0",
    "0": "0",
}


def _numeric_value(value: object) -> float | None:
    """Return an API number as a float without treating booleans as numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _parse_iso_date(value: object) -> date | None:
    """Parse an ISO YYYY-MM-DD string into a date object, or return None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _parse_repeat_days(raw: object) -> list[int]:
    """Safely parse repeatDay ('[1,2,3]' or list) into a list of ISO weekday ints."""
    if isinstance(raw, list):
        return [int(d) for d in raw if isinstance(d, (int, float)) or (isinstance(d, str) and d.isdigit())]
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = ast.literal_eval(raw)
    except (SyntaxError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [int(d) for d in parsed if isinstance(d, (int, float)) or (isinstance(d, str) and d.isdigit())]


def _night_vision_legacy_value(mode: str) -> str:
    """Derive the companion nightVision field from a nightVisionMode enum."""
    upper = mode.upper()
    if upper in ("OFF", "CLOSE"):
        return "CLOSE"
    if upper.startswith("AUTO"):
        return "AUTOMATIC"
    return "OPEN"


class Granary2VisionFeeder(Device):
    """Represents the Granary 2 Vision / Duo feeder (PLAF205)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the Granary 2 Vision feeder."""
        self._manual_feed_quantity: int | None = None
        super().__init__(*args, **kwargs)
        self.max_feed_portions = _DEFAULT_PLAF205_MAX_GRAIN_OUT
        self._sync_max_feed_portions()

    def update_data(self, data: dict) -> None:
        """Save device data and synchronize hardware portion limits."""
        super().update_data(data)
        self._sync_max_feed_portions()

    def _sync_max_feed_portions(self) -> None:
        """Update max_feed_portions from dataRealInfo.maxGrainOut when available."""
        raw = self._get_field("maxGrainOut", ("dataRealInfo", "realInfo"))
        max_out = _numeric_value(raw)
        if max_out is not None and max_out >= 1:
            self.max_feed_portions = int(round(max_out))

    def _get_field(
        self,
        key: str,
        sections: tuple[str, ...] = ("dataRealInfo", "getAttributeSetting", "baseInfo"),
    ) -> Any:
        """Look up a field across ordered device data sections without skipping False/0."""
        for section in sections:
            section_data = self._data.get(section)
            if isinstance(section_data, dict) and key in section_data and section_data[key] is not None:
                return section_data[key]
        if key in self._data and self._data[key] is not None:
            return self._data[key]
        return None

    async def _safe_fetch(self, label: str, coro, default: Any) -> Any:
        """Run an API call and log errors without aborting the rest of refresh()."""
        try:
            result = await coro
            return result if result is not None else default
        except Exception as err:
            _LOGGER.error("Error refreshing %s for Granary2VisionFeeder (%s): %s", label, self.serial, err)
            return default

    async def refresh(self) -> None:
        """Refresh all PLAF205 device data from the API without redundant or legacy calls."""
        base_info = await self._safe_fetch("base info", self.api.device_base_info(self.serial), {})
        data_real_info = await self._safe_fetch("data real info", self.api.device_data_real_info(self.serial), {})
        attribute_settings = await self._safe_fetch(
            "attribute settings", self.api.device_attribute_settings(self.serial), {}
        )
        bound_pets = await self._safe_fetch("bound pets", self.api.device_get_bound_pets(self.serial), [])
        grain_status = await self._safe_fetch("grain status", self.api.device_grain_status(self.serial), {})
        pet_eating_today = await self._safe_fetch(
            "today pet eating", self.api.device_pet_eating_today(self.serial), {}
        )
        get_upgrade = await self._safe_fetch("OTA upgrade", self.api.get_device_upgrade(self.serial), {})
        free_feeding_setting = await self._safe_fetch(
            "free feeding setting", self.api.device_get_free_feeding_setting(self.serial), {}
        )
        calendar_today = await self._safe_fetch(
            "calendar today feeding plan", self.api.device_feeding_plan_calendar_today(self.serial), {}
        )

        tz_name = (
            (data_real_info.get("timezone") if isinstance(data_real_info, dict) else None)
            or (base_info.get("timezone") if isinstance(base_info, dict) else None)
            or self._device_timezone_name()
        )
        today_str = self._today_execution_day(tz_name)
        calendar_plans = await self._fetch_upcoming_calendar_plans(
            today_str, tz_name, data_real_info if isinstance(data_real_info, dict) else {}
        )

        work_record_page = await self._safe_fetch(
            "work record page list", self.api.device_work_record_page_list(self.serial, size=25), {}
        )
        work_record_legacy: list = []
        page_records = work_record_page.get("records", []) if isinstance(work_record_page, dict) else []
        if not any(isinstance(r, dict) and r.get("type") == "GRAIN_OUTPUT_SUCCESS" for r in page_records):
            legacy = await self._safe_fetch(
                "legacy work record", self.api.get_device_work_record(self.serial), []
            )
            if isinstance(legacy, list):
                work_record_legacy = legacy

        device_events_v3 = await self._safe_fetch(
            "device events v3", self.api.device_events_v3(self.serial), []
        )
        notice_setting = await self._safe_fetch(
            "notice setting", self.api.device_notice_setting(self.serial), {}
        )
        ai_threshold_config = await self._safe_fetch(
            "AI threshold config", self.api.device_ai_threshold_config(self.serial), {}
        )
        maintain_cleaning = await self._safe_fetch(
            "cleaning maintenance", self.api.device_maintain(self.serial, "MACHINE_CLEANING"), {}
        )
        cleaning_records = await self._safe_fetch(
            "cleaning maintenance records", self.api.device_maintenance_record(self.serial, "MACHINE_CLEANING"), []
        )
        desiccant_records = await self._safe_fetch(
            "desiccant maintenance records", self.api.device_maintenance_record(self.serial, "DESICCANT"), []
        )
        tutk_info = await self._safe_fetch("TUTK camera info", self.api.tutk_info(), {})

        payload: dict[str, Any] = {}
        if isinstance(base_info, dict):
            payload.update({k: v for k, v in base_info.items() if v is not None})
        if isinstance(data_real_info, dict):
            payload.update({k: v for k, v in data_real_info.items() if v is not None})

        # Preserve a non-empty cameraId obtained from /device/device/list even if
        # baseInfo/dataRealInfo omits it or returns an empty string.
        existing_camera_id = self._data.get("cameraId")
        if (
            isinstance(existing_camera_id, str)
            and existing_camera_id.strip()
            and not (isinstance(payload.get("cameraId"), str) and payload["cameraId"].strip())
        ):
            payload["cameraId"] = existing_camera_id.strip()

        payload.update({
            "baseInfo": base_info if isinstance(base_info, dict) else {},
            "dataRealInfo": data_real_info if isinstance(data_real_info, dict) else {},
            "realInfo": data_real_info if isinstance(data_real_info, dict) else {},
            "getAttributeSetting": attribute_settings if isinstance(attribute_settings, dict) else {},
            "boundPets": bound_pets if isinstance(bound_pets, list) else [],
            "grainStatus": grain_status if isinstance(grain_status, dict) else {},
            "petEatingToday": pet_eating_today if isinstance(pet_eating_today, dict) else {},
            "getUpgrade": get_upgrade if isinstance(get_upgrade, dict) else {},
            "freeFeedingSetting": free_feeding_setting if isinstance(free_feeding_setting, dict) else {},
            "calendarFeedingPlanToday": calendar_today if isinstance(calendar_today, dict) else {},
            "calendarFeedingPlan": calendar_plans,
            "workRecordPage": work_record_page if isinstance(work_record_page, dict) else {},
            "workRecordLegacy": work_record_legacy,
            "deviceEventsV3": device_events_v3 if isinstance(device_events_v3, list) else [],
            "noticeSetting": notice_setting if isinstance(notice_setting, dict) else {},
            "aiThresholdConfig": ai_threshold_config if isinstance(ai_threshold_config, dict) else {},
            "machineCleaningMaintain": maintain_cleaning if isinstance(maintain_cleaning, dict) else {},
            "cleaningMaintenanceRecord": cleaning_records if isinstance(cleaning_records, list) else [],
            "desiccantMaintenanceRecord": desiccant_records if isinstance(desiccant_records, list) else [],
            "tutkInfo": tutk_info if isinstance(tutk_info, dict) else {},
        })
        self.update_data(payload)

    async def async_wake_up_camera(self) -> bool:
        """Send /device/device/wakeUpCamera before starting a live stream."""
        try:
            await self.api.wake_up_camera(self.serial)
            _LOGGER.debug("Camera wake-up request succeeded for %s", self.serial)
            return True
        except (PetLibroAPIError, aiohttp.ClientError) as err:
            _LOGGER.debug("Camera wake-up failed for %s (continuing anyway): %s", self.serial, err)
            return False

    async def _fetch_upcoming_calendar_plans(
        self, today_str: str, tz_name: str, data_real_info: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Fetch today's plans plus the next scheduled future day (within 7 days) if needed."""
        today_list = await self._safe_fetch(
            "calendar feeding plan list",
            self.api.device_feeding_plan_calendar_list(self.serial, today_str),
            {},
        )
        raw_plans: list[dict[str, Any]] = []
        if isinstance(today_list, dict):
            raw_plans.extend(today_list.get("plans", []) or [])
        elif isinstance(today_list, list):
            raw_plans.extend(today_list)

        # Query a 7-day calendar window so recurring plans not scheduled today are discovered.
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = dt_util.DEFAULT_TIME_ZONE
        now_local = dt_util.now(tz)
        start_local = datetime.combine(now_local.date(), time.min, tz)
        end_local = datetime.combine(now_local.date() + timedelta(days=7), time(23, 59, 59), tz)
        plan_calendar = await self._safe_fetch(
            "plan calendar",
            self.api.device_feeding_plan_calendar_get_calendar(
                self.serial,
                int(start_local.timestamp() * 1000),
                int(end_local.timestamp() * 1000),
            ),
            {},
        )
        calendar_entries = plan_calendar.get("calendar", []) if isinstance(plan_calendar, dict) else []
        future_days_with_plans = [
            entry["date"]
            for entry in calendar_entries
            if isinstance(entry, dict)
            and isinstance(entry.get("date"), str)
            and entry["date"] > today_str
            and (entry.get("planCount") or 0) > 0
        ]
        # Fetch at most the next 2 distinct future days that have plans (avoiding heavy polling).
        for future_day in future_days_with_plans[:2]:
            future_list = await self._safe_fetch(
                f"calendar feeding plan list ({future_day})",
                self.api.device_feeding_plan_calendar_list(self.serial, future_day),
                {},
            )
            if isinstance(future_list, dict):
                raw_plans.extend(future_list.get("plans", []) or [])
            elif isinstance(future_list, list):
                raw_plans.extend(future_list)

        return self._normalize_calendar_plans(raw_plans, tz_name, data_real_info)

    def _device_timezone_name(self) -> str:
        """Return the device's IANA timezone name, falling back to Home Assistant's timezone."""
        for section in ("dataRealInfo", "realInfo", "baseInfo"):
            tz = (self._data.get(section) or {}).get("timezone")
            if isinstance(tz, str) and tz:
                return tz
        return str(dt_util.DEFAULT_TIME_ZONE)

    def _today_execution_day(self, tz_name: str | None = None) -> str:
        """Return today's YYYY-MM-DD date in the device's timezone."""
        target_tz = tz_name or self._device_timezone_name()
        try:
            return dt_util.now(ZoneInfo(target_tz)).strftime("%Y-%m-%d")
        except Exception:
            return dt_util.now().strftime("%Y-%m-%d")

    def _normalize_calendar_plans(
        self,
        plans: list,
        tz_name: str | None = None,
        data_real_info: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Normalize and deduplicate calendar feeding plan entries."""
        timezone = tz_name or self._device_timezone_name()
        real_info = data_real_info if data_real_info is not None else (self._data.get("dataRealInfo") or {})
        meal_call_switch = bool(real_info.get("mealCallSwitch", False))
        normalized_by_id: dict[str, dict[str, Any]] = {}
        for plan in plans:
            if not isinstance(plan, dict):
                continue
            plan_id = plan.get("id") or plan.get("planId")
            if plan_id is None:
                continue
            key = str(plan_id)
            if key in normalized_by_id:
                continue
            normalized_by_id[key] = {
                **plan,
                "id": plan_id,
                "timezone": plan.get("timezone") or timezone,
                "repeatDay": plan.get("repeatDay") or "[]",
                "enableAudio": plan.get("enableAudio", meal_call_switch),
            }
        return list(normalized_by_id.values())

    # ── Connectivity & Power ──────────────────────────────────────────────

    @property
    def available(self) -> bool:
        """Return whether the device is online."""
        return self.online

    @property
    def online(self) -> bool:
        """Return whether the device is connected to Petlibro cloud."""
        return bool(self._get_field("online", ("dataRealInfo", "realInfo", "baseInfo")) or False)

    @property
    def wifi_ssid(self) -> str:
        """Return the connected Wi-Fi SSID."""
        value = self._get_field("wifiSsid", ("dataRealInfo", "realInfo"))
        return value if isinstance(value, str) and value else "unknown"

    @property
    def wifi_rssi(self) -> int:
        """Return Wi-Fi signal strength in dBm."""
        value = self._get_field("wifiRssi", ("dataRealInfo", "realInfo"))
        return value if isinstance(value, int) and not isinstance(value, bool) else -100

    @property
    def wifi_rssi_level(self) -> int | None:
        """Return Wi-Fi signal quality level (0-3)."""
        value = self._get_field("wifiRssiLevel", ("dataRealInfo", "realInfo"))
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @property
    def power_connected(self) -> bool | None:
        """Return True when powered via AC mains (powerType == 3 or powerState == 'USING')."""
        power_type = self._get_field("powerType", ("dataRealInfo", "realInfo"))
        if isinstance(power_type, int) and not isinstance(power_type, bool):
            return power_type == 3
        power_state = self._get_field("powerState", ("dataRealInfo", "realInfo"))
        if isinstance(power_state, str) and power_state:
            return power_state.upper() == "USING"
        power_mode = self._get_field("powerMode", ("dataRealInfo", "realInfo", "getAttributeSetting"))
        if isinstance(power_mode, int) and not isinstance(power_mode, bool):
            return power_mode == 1
        return None

    @property
    def power_mode(self) -> int | None:
        """Return numeric power mode (1 = AC/normal)."""
        value = self._get_field("powerMode", ("dataRealInfo", "realInfo", "getAttributeSetting"))
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @property
    def battery_state(self) -> str:
        """Return qualitative backup battery state."""
        value = self._get_field("batteryState", ("dataRealInfo", "realInfo"))
        return str(value) if value is not None else "unknown"

    @property
    def electric_quantity(self) -> float:
        """Return backup battery percentage (0-100)."""
        value = _numeric_value(self._get_field("electricQuantity", ("dataRealInfo", "realInfo")))
        return value if value is not None else 0.0

    # ── Feeding, Dispensing & Bowl Telemetry ──────────────────────────────

    @property
    def today_feeding_quantities(self) -> list[int]:
        """Return list of dispensed portion counts today."""
        return self._data.get("grainStatus", {}).get("todayFeedingQuantities", [])

    @property
    def today_feeding_quantity(self) -> float:
        """Return total dispensed portions today."""
        quantity = _numeric_value(self._data.get("grainStatus", {}).get("todayFeedingQuantity"))
        return quantity if quantity is not None else 0.0

    @property
    def today_feeding_times(self) -> int:
        """Return number of dispense events today."""
        times = self._data.get("grainStatus", {}).get("todayFeedingTimes")
        return times if isinstance(times, int) and not isinstance(times, bool) else 0

    @property
    def today_eating_amount(self) -> float | None:
        """Return total food actually eaten today (in grams) from /data/petEating/today."""
        return _numeric_value(self._data.get("petEatingToday", {}).get("totalIntake"))

    @property
    def today_eating_times(self) -> int | None:
        """Return total eating sessions detected today from /data/petEating/today."""
        times = self._data.get("petEatingToday", {}).get("totalTimes")
        return times if isinstance(times, int) and not isinstance(times, bool) else None

    @property
    def today_eating_pets(self) -> list[dict[str, Any]]:
        """Return per-pet eating breakdown from /data/petEating/today."""
        pets_info = self._data.get("petEatingToday", {}).get("petsInfo")
        return pets_info if isinstance(pets_info, list) else []

    @property
    def food_dispenser_state(self) -> bool:
        """Return True if the food outlet is obstructed (grainOutletState == False)."""
        value = self._get_field("grainOutletState", ("dataRealInfo", "realInfo"))
        return not bool(True if value is None else value)

    @property
    def food_low(self) -> bool:
        """Return True if the food hopper is low (surplusGrain == False)."""
        value = self._get_field("surplusGrain", ("dataRealInfo", "realInfo"))
        return not bool(True if value is None else value)

    @property
    def left_food_low(self) -> bool | None:
        """Return True if the left grain warehouse is low (dual-bowl models only)."""
        if not self.supports_dual_bowl:
            return None
        value = self._get_field("leftWarehouseSurplusGrain", ("dataRealInfo", "realInfo", "getAttributeSetting"))
        return None if value is None else not bool(value)

    @property
    def right_food_low(self) -> bool | None:
        """Return True if the right grain warehouse is low (dual-bowl models only)."""
        if not self.supports_dual_bowl:
            return None
        value = self._get_field("rightWarehouseSurplusGrain", ("dataRealInfo", "realInfo", "getAttributeSetting"))
        return None if value is None else not bool(value)

    @property
    def bowl_mode(self) -> str | None:
        """Return the configured bowl mode (SINGLE_BOWL, DOUBLE_BOWL, SPECIAL_PET_SINGLE_BOWL)."""
        value = self._get_field("bowlMode", ("dataRealInfo", "realInfo", "getAttributeSetting"))
        return value if isinstance(value, str) else None

    @property
    def supports_single_bowl(self) -> bool:
        """Return whether this device uses single-bowl telemetry."""
        return self.bowl_mode in ("SINGLE_BOWL", "SPECIAL_PET_SINGLE_BOWL")

    @property
    def supports_dual_bowl(self) -> bool:
        """Return whether this device reports separate left/right bowl telemetry."""
        return self.bowl_mode not in (None, "SINGLE_BOWL", "SPECIAL_PET_SINGLE_BOWL")

    @property
    def remaining_food_weight(self) -> float | None:
        """Return the food remaining in a single bowl, in grams."""
        if not self.supports_single_bowl:
            return None
        return _numeric_value(self._get_field("remainingGrain", ("dataRealInfo", "realInfo")))

    @property
    def left_remaining_food_weight(self) -> float | None:
        """Return the food remaining in the left bowl, in grams."""
        if not self.supports_dual_bowl:
            return None
        return _numeric_value(self._get_field("leftRemainingGrain", ("dataRealInfo", "realInfo")))

    @property
    def right_remaining_food_weight(self) -> float | None:
        """Return the food remaining in the right bowl, in grams."""
        if not self.supports_dual_bowl:
            return None
        return _numeric_value(self._get_field("rightRemainingGrain", ("dataRealInfo", "realInfo")))

    @property
    def auto_feed_max_weight(self) -> float | None:
        """Return the configured automatic-feed bowl maximum, in grams."""
        return _numeric_value(self._get_field("autoFeedMaxWeight", ("dataRealInfo", "realInfo")))

    @property
    def max_feedable(self) -> float | None:
        """Return the number of additional portions feedable into a single bowl."""
        if not self.supports_single_bowl:
            return None
        return _numeric_value(self._get_field("maxFeedable", ("dataRealInfo", "realInfo")))

    @property
    def left_max_feedable(self) -> float | None:
        """Return the number of additional portions feedable into the left bowl."""
        if not self.supports_dual_bowl:
            return None
        return _numeric_value(self._get_field("leftMaxFeedable", ("dataRealInfo", "realInfo")))

    @property
    def right_max_feedable(self) -> float | None:
        """Return the number of additional portions feedable into the right bowl."""
        if not self.supports_dual_bowl:
            return None
        return _numeric_value(self._get_field("rightMaxFeedable", ("dataRealInfo", "realInfo")))

    @property
    def portion_to_gram_ratio(self) -> float | None:
        """Return the number of grams represented by one feeder portion."""
        return _numeric_value(self._get_field("portionToGramRatio", ("dataRealInfo", "realInfo")))

    @property
    def grams_per_portion(self) -> float:
        """Return effective grams per portion (dynamic ratio with 10 g fallback)."""
        ratio = self.portion_to_gram_ratio
        return ratio if ratio is not None and ratio > 0 else _DEFAULT_GRAMS_PER_PORTION

    @property
    def auto_stop_feed_enabled(self) -> bool | None:
        """Return whether feeding stops at the configured bowl maximum."""
        value = self._get_field("autoStopFeedSwitch", ("dataRealInfo", "realInfo"))
        return value if isinstance(value, bool) else None

    @property
    def running_state(self) -> str:
        """Return current device running state (e.g. IDLE, RUNNING)."""
        value = self._get_field("runningState", ("dataRealInfo", "realInfo"))
        return str(value) if value is not None else "IDLE"

    @property
    def weight_state(self) -> str | None:
        """Return weighing sensor health state (e.g. NORMAL)."""
        value = self._get_field("weightState", ("dataRealInfo", "realInfo"))
        return str(value) if value is not None else None

    # ── Work Records (pageList + legacy fallback) ─────────────────────────

    def _page_records(self) -> list[dict[str, Any]]:
        """Return activity records from /device/workRecord/pageList."""
        records = self._data.get("workRecordPage", {}).get("records", [])
        return [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []

    def _first_grain_output_record(self) -> dict[str, Any] | None:
        """Return the most recent GRAIN_OUTPUT_SUCCESS record from pageList or legacy list."""
        for record in self._page_records():
            if record.get("type") == "GRAIN_OUTPUT_SUCCESS":
                return record
        raw_legacy = self._data.get("workRecordLegacy", [])
        if isinstance(raw_legacy, list):
            for day_entry in raw_legacy:
                if not isinstance(day_entry, dict):
                    continue
                for record in day_entry.get("workRecords", []) or []:
                    if isinstance(record, dict) and record.get("type") == "GRAIN_OUTPUT_SUCCESS":
                        return record
        return None

    @property
    def last_feed_time(self) -> datetime | None:
        """Return the timestamp (UTC) of the last successful food dispense."""
        record = self._first_grain_output_record()
        if not record:
            return None
        timestamp_ms = _numeric_value(record.get("recordTime"))
        if timestamp_ms and timestamp_ms > 0:
            return dt_util.utc_from_timestamp(timestamp_ms / 1000)
        return None

    @property
    def last_feed_quantity(self) -> int:
        """Return the dispensed portion count of the last successful feed."""
        record = self._first_grain_output_record()
        if not record:
            return 0
        for key in ("actualGrainNum", "grainNum"):
            val = record.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
        return 0

    @property
    def last_eating_record(self) -> dict[str, Any] | None:
        """Return the most recent MEAL_RECORD / PET_EATING_RECORD_EVENT from pageList."""
        for record in self._page_records():
            if (
                record.get("type") == "MEAL_RECORD"
                or record.get("eventType") == "PET_EATING_RECORD_EVENT"
            ):
                return record
        return None

    @property
    def last_eating_time(self) -> datetime | None:
        """Return the timestamp (UTC) of the most recent meal eaten by a pet."""
        record = self.last_eating_record
        if not record:
            return None
        timestamp_ms = _numeric_value(record.get("recordTime"))
        if timestamp_ms and timestamp_ms > 0:
            return dt_util.utc_from_timestamp(timestamp_ms / 1000)
        return None

    @property
    def last_eating_pet(self) -> str | None:
        """Return the name of the pet from the most recent meal record."""
        record = self.last_eating_record
        if not record:
            return None
        pet_name = record.get("petName")
        return str(pet_name) if isinstance(pet_name, str) and pet_name.strip() else "Unknown"

    @property
    def last_event_with_thumbnail(self) -> dict[str, Any] | None:
        """Return the most recent work record containing a thumbnailSignedUrl."""
        for record in self._page_records():
            url = record.get("thumbnailSignedUrl")
            if isinstance(url, str) and url.strip():
                return record
        return None

    @property
    def last_event_thumbnail_url(self) -> str | None:
        """Return the signed URL of the most recent activity thumbnail."""
        record = self.last_event_with_thumbnail
        return record.get("thumbnailSignedUrl") if record else None

    @property
    def last_event_thumbnail_id(self) -> str | None:
        """Return a stable cache key for the most recent thumbnail record."""
        record = self.last_event_with_thumbnail
        if not record:
            return None
        return str(record.get("id") or record.get("recordTime") or "")

    # ── Alerts & Diagnostics (deviceEventsV3 + exceptionMessage) ──────────

    @property
    def active_events(self) -> list[dict[str, Any]]:
        """Return normalized active device alerts from /data/event/deviceEventsV3."""
        raw = self._data.get("deviceEventsV3", [])
        if not isinstance(raw, list):
            return []
        alerts: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            event_key = item.get("eventKey") or item.get("eventName")
            if not event_key:
                continue
            i18n_map = item.get("newI18nMap") or item.get("i18nMap") or {}
            message = ""
            if isinstance(i18n_map, dict):
                for val in i18n_map.values():
                    if isinstance(val, str) and len(val) > len(message):
                        message = val
            alerts.append({
                "event_key": str(event_key),
                "event_name": str(item.get("eventName") or event_key),
                "error_code": item.get("errorCode"),
                "message": message,
            })
        return alerts

    @property
    def exception_message(self) -> str:
        """Return active device exception message (empty string when normal)."""
        value = self._get_field("exceptionMessage", ("dataRealInfo", "realInfo"))
        return value.strip() if isinstance(value, str) else ""

    @property
    def device_alert(self) -> bool:
        """Return True if any active hardware/battery/feeder alert is reported."""
        return bool(self.active_events) or bool(self.exception_message)

    # ── Feeding Mode, Free Feeding & Calendar Feeding Plans ───────────────

    @property
    def feeding_mode(self) -> str | None:
        """Return the active feeding mode: 'FREE' (Smart Feed) or 'PLAN' (schedule)."""
        value = self._get_field("feedingMode", ("dataRealInfo", "realInfo"))
        return value if isinstance(value, str) else None

    @property
    def feeding_plan_state(self) -> bool:
        """Return True when the device is in schedule-based ('PLAN') feeding mode."""
        if self.feeding_mode is not None:
            return self.feeding_mode == "PLAN"
        return bool(self._get_field("enableFeedingPlan", ("baseInfo", "dataRealInfo")) or False)

    @property
    def enable_feeding_plan(self) -> bool:
        """Alias for feeding_plan_state."""
        return self.feeding_plan_state

    @property
    def feeding_plan_today_data(self) -> dict[str, Any]:
        """Return today's feeding plan data from /device/feeding/plan/calendar/today."""
        return self._data.get("calendarFeedingPlanToday", {})

    @property
    def today_feeding_plan_state(self) -> bool:
        """Return True if all of today's scheduled plans are skipped."""
        return bool(self.feeding_plan_today_data.get("allSkipped", False))

    @property
    def today_feeding_schedule_active(self) -> bool:
        """Return True when in PLAN mode with at least one non-skipped plan today."""
        if self.feeding_mode == "FREE":
            return False
        plans = self.feeding_plan_today_data.get("plans") or []
        return bool(plans) and not self.today_feeding_plan_state

    @property
    def feeding_plan_data(self) -> dict[str, dict[str, Any]]:
        """Return normalized calendar feeding plans keyed by string plan ID."""
        return {
            str(plan["id"]): plan
            for plan in self._data.get("calendarFeedingPlan", [])
            if isinstance(plan, dict) and "id" in plan
        } or {}

    @property
    def get_next_feed(self) -> dict[str, Any]:
        """Return the next scheduled feed when in PLAN mode, or empty in FREE mode."""
        if self.feeding_mode == "FREE":
            return {}

        now_utc = dt_util.now(dt_util.UTC)
        today_plans = self.feeding_plan_today_data.get("plans") or []
        skipped_or_done_today = {
            int(p["planId"])
            for p in today_plans
            if isinstance(p, dict) and "planId" in p and p.get("state") in (2, 3, 4)
        }
        next_feed: dict[str, Any] = {}

        for feed in self.feeding_plan_data.values():
            if not (feed.get("id") and feed.get("enable") and ":" in str(feed.get("executionTime", ""))):
                continue

            try:
                timezone = ZoneInfo(feed.get("timezone", "UTC"))
            except Exception:
                timezone = dt_util.UTC
            now_local = now_utc.astimezone(timezone)
            try:
                hour, minute = map(int, str(feed["executionTime"]).split(":")[:2])
            except ValueError:
                continue

            repeat_days = _parse_repeat_days(feed.get("repeatDay"))
            plan_id = int(feed["id"])
            candidate_dt_local: datetime | None = None

            if not repeat_days:
                exec_day = _parse_iso_date(feed.get("executionDay") or feed.get("startExecutionDay"))
                target_date = exec_day or now_local.date()
                plan_dt_local = datetime.combine(target_date, time(hour, minute), timezone)
                if plan_dt_local > now_local and not (
                    target_date == now_local.date() and plan_id in skipped_or_done_today
                ):
                    candidate_dt_local = plan_dt_local
            else:
                for offset in range(8):
                    day_dt_local = now_local + timedelta(days=offset)
                    if day_dt_local.isoweekday() not in repeat_days:
                        continue
                    if offset == 0 and plan_id in skipped_or_done_today:
                        continue
                    plan_dt_local = datetime.combine(day_dt_local.date(), time(hour, minute), timezone)
                    if plan_dt_local > now_local:
                        candidate_dt_local = plan_dt_local
                        break

            if candidate_dt_local is not None:
                candidate_dt_utc = candidate_dt_local.astimezone(dt_util.UTC)
                if not next_feed or candidate_dt_utc < next_feed["utc_time"]:
                    next_feed = {
                        "id": plan_id,
                        "utc_time": candidate_dt_utc,
                    }

        return next_feed

    @property
    def next_feed_time(self) -> datetime | None:
        """Return the next scheduled feed time as a UTC datetime, or None."""
        next_feed = self.get_next_feed
        return next_feed.get("utc_time") if next_feed else None

    @property
    def next_feed_quantity(self) -> int | None:
        """Return the next scheduled feed portion count, or None when none is scheduled."""
        next_feed = self.get_next_feed
        if not next_feed or (plan_id := next_feed.get("id")) is None:
            return None
        feeding_plan = self.feeding_plan_data.get(str(plan_id), {})
        if not feeding_plan:
            return None
        grain_num = feeding_plan.get("grainNum")
        if isinstance(grain_num, int) and not isinstance(grain_num, bool) and grain_num > 0:
            return grain_num
        left = feeding_plan.get("leftGrainNum") or 0
        right = feeding_plan.get("rightGrainNum") or 0
        total = (left if isinstance(left, int) else 0) + (right if isinstance(right, int) else 0)
        return total if total > 0 else (grain_num if isinstance(grain_num, int) else 0)

    @property
    def manual_feed_quantity(self) -> int:
        """Return selected manual feed portion count (1..max_feed_portions)."""
        if self._manual_feed_quantity is None:
            self._manual_feed_quantity = 1
        return max(1, min(int(self._manual_feed_quantity), self.max_feed_portions))

    @manual_feed_quantity.setter
    def manual_feed_quantity(self, value: float) -> None:
        """Set selected manual feed portion count."""
        self._manual_feed_quantity = max(1, min(int(round(value)), self.max_feed_portions))

    async def set_manual_feed_quantity(self, value: float) -> None:
        """Set manual feed quantity clamped to valid hardware range."""
        self.manual_feed_quantity = value

    @property
    def free_feeding_per_grain(self) -> float | None:
        """Return portions dispensed per Free Feeding top-up (1..6)."""
        return _numeric_value(
            self._get_field("freePerGrainNum", ("freeFeedingSetting", "dataRealInfo", "realInfo"))
        )

    @property
    def free_feeding_daily_max(self) -> float | None:
        """Return max portions allowed per day in Free Feeding (1..32)."""
        return _numeric_value(
            self._get_field("freeDailyMaxNum", ("freeFeedingSetting", "dataRealInfo", "realInfo"))
        )

    @property
    def free_feeding_leftover_weight(self) -> float | None:
        """Return leftover threshold (g) that pauses Free Feeding (3..10)."""
        return _numeric_value(
            self._get_field("freeLeftoverWeight", ("freeFeedingSetting", "dataRealInfo", "realInfo"))
        )

    # ── Maintenance ───────────────────────────────────────────────────────

    @property
    def remaining_cleaning_days(self) -> float | None:
        """Return days remaining until the next machine cleaning."""
        maintain_days = _numeric_value(self._data.get("machineCleaningMaintain", {}).get("days"))
        if maintain_days is not None:
            return maintain_days
        return _numeric_value(self._get_field("remainingCleaningDays", ("dataRealInfo", "realInfo", "baseInfo")))

    @property
    def cleaning_cycle(self) -> float | None:
        """Return the machine cleaning frequency in days."""
        maintain_freq = _numeric_value(self._data.get("machineCleaningMaintain", {}).get("frequency"))
        if maintain_freq is not None:
            return maintain_freq
        return _numeric_value(self._get_field("machineCleaningFrequency", ("dataRealInfo", "realInfo")))

    @property
    def last_clean_date(self) -> date | None:
        """Return the date of the last machine cleaning (maintain.lastRecord with maintenanceRecord fallback)."""
        direct = _parse_iso_date(self._data.get("machineCleaningMaintain", {}).get("lastRecord"))
        if direct is not None:
            return direct
        records = self._data.get("cleaningMaintenanceRecord", [])
        if not isinstance(records, list):
            return None
        dates = [parsed for item in records if (parsed := _parse_iso_date(item)) is not None]
        return max(dates) if dates else None

    @property
    def remaining_desiccant(self) -> float | None:
        """Return days remaining until the next desiccant replacement."""
        return _numeric_value(self._get_field("remainingDesiccantDays", ("dataRealInfo", "realInfo")))

    @property
    def desiccant_frequency(self) -> float | None:
        """Return the desiccant replacement frequency in days."""
        return _numeric_value(self._get_field("changeDesiccantFrequency", ("dataRealInfo", "realInfo")))

    @property
    def last_desiccant_date(self) -> date | None:
        """Return the date of the most recent desiccant replacement."""
        records = self._data.get("desiccantMaintenanceRecord", [])
        if not isinstance(records, list):
            return None
        dates = [parsed for item in records if (parsed := _parse_iso_date(item)) is not None]
        return max(dates) if dates else None

    # ── Sleep Mode, Light, Sound, Child Lock, Meal Call, OTA, Notices ─────

    @property
    def whether_in_sleep_mode(self) -> bool:
        """Return whether the device is currently in sleep mode (real-time state)."""
        return bool(self._get_field("whetherInSleepMode", ("dataRealInfo", "realInfo", "getAttributeSetting")) or False)

    @property
    def sleep_mode_enabled(self) -> bool:
        """Return whether sleep mode is enabled in settings."""
        return bool(self._get_field("enableSleepMode", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def light_switch(self) -> bool:
        """Return whether the status indicator LED is enabled."""
        return bool(self._get_field("lightSwitch", ("getAttributeSetting", "dataRealInfo", "realInfo")) or False)

    @property
    def sound_switch(self) -> bool:
        """Return whether device sound is enabled."""
        return bool(self._get_field("soundSwitch", ("getAttributeSetting", "dataRealInfo", "realInfo")) or False)

    @property
    def sound_level(self) -> float:
        """Return the current speaker volume level (0-100)."""
        value = _numeric_value(self._get_field("volume", ("getAttributeSetting", "dataRealInfo", "realInfo")))
        return value if value is not None else 0.0

    @property
    def child_lock_switch(self) -> bool:
        """Return whether hardware button (child) lock is enabled."""
        for key in ("disableHardwareButton", "childLockSwitch"):
            val = self._get_field(key, ("getAttributeSetting", "dataRealInfo", "realInfo"))
            if val is not None:
                return bool(val)
        return False

    @property
    def meal_call_switch(self) -> bool:
        """Return whether meal call voice playback is enabled."""
        return bool(self._get_field("mealCallSwitch", ("dataRealInfo", "realInfo", "getAttributeSetting")) or False)

    @property
    def auto_upgrade_enabled(self) -> bool:
        """Return whether automatic firmware updates are enabled."""
        return bool(self._get_field("enableAutoUpgrade", ("getAttributeSetting", "baseInfo", "dataRealInfo")) or False)

    @property
    def notifications_enabled(self) -> bool:
        """Return whether device push notifications are enabled."""
        return bool(self._get_field("enableNotice", ("noticeSetting", "baseInfo", "dataRealInfo")) or False)

    # ── Camera, Night Vision, Recording & AI Detections ───────────────────

    @property
    def camera_id(self) -> str:
        """Return the camera TUTK/Kalay UID from realInfo/baseInfo or device list."""
        val = self._get_field("cameraId", ("dataRealInfo", "realInfo", "baseInfo"))
        return val.strip() if isinstance(val, str) and val.strip() else ""

    @property
    def camera_auth_info(self) -> str | None:
        """Return per-device Kalay/TUTK camera auth info from dataRealInfo."""
        val = self._get_field("cameraAuthInfo", ("dataRealInfo", "realInfo"))
        return val.strip() if isinstance(val, str) and val.strip() else None

    @property
    def tutk_user_token(self) -> str | None:
        """Return account-level Kalay/TUTK user token."""
        val = self._data.get("tutkInfo", {}).get("userToken")
        return val.strip() if isinstance(val, str) and val.strip() else None

    @property
    def tutk_app_url(self) -> str | None:
        """Return account-level Kalay/TUTK app URL."""
        val = self._data.get("tutkInfo", {}).get("appTutkUrl")
        return val.strip() if isinstance(val, str) and val.strip() else None

    @property
    def enable_camera(self) -> bool:
        """Return whether the camera hardware is enabled (falls back to camera_switch if omitted)."""
        val = self._get_field("enableCamera", ("dataRealInfo", "realInfo", "getAttributeSetting"))
        if val is not None:
            return bool(val)
        return self.camera_switch

    @property
    def camera_switch(self) -> bool:
        """Return whether the camera is switched on."""
        return bool(self._get_field("cameraSwitch", ("getAttributeSetting", "dataRealInfo", "realInfo")) or False)

    @property
    def resolution(self) -> str | None:
        """Return camera resolution enum (e.g. 'P1080', 'P720')."""
        val = self._get_field("resolution", ("getAttributeSetting", "dataRealInfo", "realInfo"))
        return str(val) if val is not None else None

    @property
    def night_vision(self) -> str | None:
        """Return active night vision mode from getAttributeSetting.nightVisionMode."""
        val = self._get_field("nightVisionMode", ("getAttributeSetting", "dataRealInfo"))
        if val is None:
            val = self._get_field("nightVision", ("getAttributeSetting", "dataRealInfo"))
        return str(val) if val is not None else None

    @property
    def night_vision_sensitivity(self) -> str | None:
        """Return night vision trigger sensitivity (LOW / MEDIUM / HIGH)."""
        val = self._get_field("nightVisionSensitivity", ("getAttributeSetting", "dataRealInfo", "realInfo"))
        return str(val) if val is not None else None

    @property
    def video_record_switch(self) -> bool:
        """Return whether local microSD video recording is enabled."""
        return bool(self._get_field("videoRecordSwitch", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def video_record_mode(self) -> str | None:
        """Return local video recording mode (e.g. 'CONTINUOUS', 'EVENT')."""
        val = self._get_field("videoRecordMode", ("getAttributeSetting", "dataRealInfo"))
        return str(val) if val is not None else None

    @property
    def cloud_video_record_switch(self) -> bool:
        """Return whether Cloud video recording is enabled."""
        return bool(self._get_field("cloudVideoRecordSwitch", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def feeding_video_switch(self) -> bool:
        """Return whether meal-triggered video recording is enabled."""
        return bool(self._get_field("feedingVideoSwitch", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def video_watermark_switch(self) -> bool:
        """Return whether the video timestamp/logo watermark is enabled."""
        return bool(self._get_field("videoWatermarkSwitch", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def ai_assistant_enabled(self) -> bool:
        """Return whether the device AI assistant is enabled."""
        return bool(self._get_field("enableAiAssistant", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def pet_detection_switch(self) -> bool:
        """Return whether AI pet detection is enabled."""
        return bool(self._get_field("petDetectionSwitch", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def human_detection_switch(self) -> bool:
        """Return whether AI human detection is enabled."""
        return bool(self._get_field("enableHumanDetection", ("getAttributeSetting", "dataRealInfo", "realInfo")) or False)

    @property
    def motion_detection_switch(self) -> bool:
        """Return whether motion detection is enabled."""
        return bool(self._get_field("motionDetectionSwitch", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def sound_detection_switch(self) -> bool:
        """Return whether sound detection is enabled."""
        return bool(self._get_field("soundDetectionSwitch", ("getAttributeSetting", "dataRealInfo")) or False)

    @property
    def fill_light_enabled(self) -> bool:
        """Return whether the camera white fill light on detection is enabled."""
        return bool(self._get_field("enableFillLight", ("getAttributeSetting", "dataRealInfo", "realInfo")) or False)

    @property
    def human_blur_enabled(self) -> bool:
        """Return whether human privacy blur is enabled."""
        return bool(self._get_field("enableHumanBlur", ("getAttributeSetting", "dataRealInfo", "realInfo")) or False)

    @property
    def motion_sensitivity_level(self) -> int | None:
        """Return motion detection sensitivity level (0-10)."""
        val = _numeric_value(
            self._get_field("motionSensitivityLevel", ("getAttributeSetting", "dataRealInfo", "realInfo"))
        )
        return int(round(val)) if val is not None else None

    @property
    def ai_detection_level(self) -> str | None:
        """Return AI detection sensitivity level ('low', 'middle', 'high') from getAiThresholdConfig."""
        config = self._data.get("aiThresholdConfig")
        if not isinstance(config, dict):
            return None
        detection = config.get("detection")
        if not isinstance(detection, dict):
            return None
        raw_level = detection.get("currentLevel")
        if raw_level is None:
            return None
        return _AI_THRESHOLD_LEVEL_TO_OPTION.get(str(raw_level))

    @property
    def ai_recognition_level(self) -> str | None:
        """Return AI pet recognition (ReID) sensitivity level ('low', 'middle', 'high') from getAiThresholdConfig."""
        config = self._data.get("aiThresholdConfig")
        if not isinstance(config, dict):
            return None
        recognition = config.get("recognition")
        if not isinstance(recognition, dict):
            return None
        raw_level = recognition.get("currentLevel")
        if raw_level is None:
            return None
        return _AI_THRESHOLD_LEVEL_TO_OPTION.get(str(raw_level))

    # ── Firmware / OTA Properties ─────────────────────────────────────────

    @property
    def update_available(self) -> bool:
        """Return True if a firmware update is available."""
        return bool(self._data.get("getUpgrade", {}).get("jobItemId"))

    @property
    def update_release_notes(self) -> str | None:
        """Return firmware release notes if available."""
        upgrade_data = self._data.get("getUpgrade")
        return upgrade_data.get("upgradeDesc") if isinstance(upgrade_data, dict) else None

    @property
    def update_version(self) -> str | None:
        """Return target firmware version if available."""
        upgrade_data = self._data.get("getUpgrade")
        return upgrade_data.get("targetVersion") if isinstance(upgrade_data, dict) else None

    @property
    def update_name(self) -> str | None:
        """Return firmware update job name if available."""
        upgrade_data = self._data.get("getUpgrade")
        return upgrade_data.get("jobName") if isinstance(upgrade_data, dict) else None

    @property
    def update_progress(self) -> float:
        """Return firmware update progress (0..100)."""
        upgrade_data = self._data.get("getUpgrade")
        if not isinstance(upgrade_data, dict):
            return 0.0
        progress = _numeric_value(upgrade_data.get("progress"))
        return progress if progress is not None else 0.0

    # ── Setting Payload Builders ──────────────────────────────────────────

    def _build_camera_setting_payload(self, **overrides: Any) -> dict[str, Any]:
        """Build a full /device/setting/updateCameraSetting payload preserving current settings."""
        payload: dict[str, Any] = {}
        for key, default in _CAMERA_SETTING_DEFAULTS.items():
            val = self._get_field(key, ("getAttributeSetting", "dataRealInfo", "realInfo"))
            payload[key] = default if val is None else val
        for key in _CAMERA_OPTIONAL_KEYS:
            val = self._get_field(key, ("getAttributeSetting", "dataRealInfo"))
            if val is not None:
                payload[key] = val
        payload.update(overrides)
        return payload

    def _build_detection_setting_payload(self, **overrides: Any) -> dict[str, Any]:
        """Build a /device/setting/updateDetectionSetting payload preserving current settings."""
        payload: dict[str, Any] = {}
        for key in _DETECTION_SETTING_KEYS:
            val = self._get_field(key, ("getAttributeSetting", "dataRealInfo"))
            if val is not None:
                payload[key] = val
        payload.update(overrides)
        return payload

    def _build_pc_camera_setting_payload(self, **overrides: Any) -> dict[str, Any]:
        """Build a full /device/setting/updatePCCameraSetting payload preserving current settings."""
        payload: dict[str, Any] = {}
        for key, default in _PC_CAMERA_SETTING_DEFAULTS.items():
            val = self._get_field(key, ("getAttributeSetting", "dataRealInfo", "realInfo"))
            payload[key] = default if val is None else val
        payload.update(overrides)
        return payload

    # ── Control Methods ───────────────────────────────────────────────────

    async def set_manual_feed(self) -> None:
        """Trigger manual feeding with the configured portion count."""
        feed_quantity = self.manual_feed_quantity
        _LOGGER.debug("Triggering manual feed (%d portions) for %s", feed_quantity, self.serial)
        try:
            await self.api.set_manual_feed(self.serial, feed_quantity)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to trigger manual feed for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error triggering manual feed: {err}") from err

    async def stop_feeding(self) -> None:
        """Immediately stop an in-progress dispense."""
        _LOGGER.debug("Stopping feeding for %s", self.serial)
        try:
            await self.api.stop_feeding(self.serial)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to stop feeding for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error stopping feeding: {err}") from err

    async def tare_bowl(self, bowl: str = "SINGLE") -> None:
        """Zero/tare the bowl weighing sensor."""
        _LOGGER.debug("Taring bowl (%s) for %s", bowl, self.serial)
        try:
            await self.api.bowl_weight_clear(self.serial, bowl)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to tare bowl for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error taring bowl: {err}") from err

    async def release_motor_stuck(self) -> None:
        """Trigger motor unstuck sequence."""
        _LOGGER.debug("Triggering motor unstuck for %s", self.serial)
        try:
            await self.api.release_motor_stuck(self.serial)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to release stuck motor for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error releasing stuck motor: {err}") from err

    async def set_light_on(self) -> None:
        """Turn on status indicator LED while preserving schedule settings."""
        await self._set_light(True)

    async def set_light_off(self) -> None:
        """Turn off status indicator LED while preserving schedule settings."""
        await self._set_light(False)

    async def _set_light(self, enable: bool) -> None:
        aging_type = self._get_field("lightAgingType", ("getAttributeSetting", "dataRealInfo")) or 1
        start_time = self._get_field("lightingStartTime", ("getAttributeSetting", "dataRealInfo"))
        end_time = self._get_field("lightingEndTime", ("getAttributeSetting", "dataRealInfo"))
        try:
            if enable:
                await self.api.set_light_on(
                    self.serial,
                    light_aging_type=int(aging_type),
                    lighting_start_time=start_time,
                    lighting_end_time=end_time,
                )
            else:
                await self.api.set_light_off(
                    self.serial,
                    light_aging_type=int(aging_type),
                    lighting_start_time=start_time,
                    lighting_end_time=end_time,
                )
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set indicator light for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting indicator light: {err}") from err

    async def set_sound_on(self) -> None:
        """Enable device sound while preserving schedule settings."""
        await self._set_sound(True)

    async def set_sound_off(self) -> None:
        """Disable device sound while preserving schedule settings."""
        await self._set_sound(False)

    async def _set_sound(self, enable: bool) -> None:
        aging_type = self._get_field("soundAgingType", ("getAttributeSetting", "dataRealInfo")) or 1
        start_time = self._get_field("soundStartTime", ("getAttributeSetting", "dataRealInfo"))
        end_time = self._get_field("soundEndTime", ("getAttributeSetting", "dataRealInfo"))
        try:
            if enable:
                await self.api.set_sound_on(
                    self.serial,
                    sound_aging_type=int(aging_type),
                    sound_start_time=start_time,
                    sound_end_time=end_time,
                )
            else:
                await self.api.set_sound_off(
                    self.serial,
                    sound_aging_type=int(aging_type),
                    sound_start_time=start_time,
                    sound_end_time=end_time,
                )
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set sound for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting sound: {err}") from err

    async def set_sound_level(self, value: float) -> None:
        """Set speaker volume level (0-100)."""
        volume = max(0, min(100, int(round(value))))
        _LOGGER.debug("Setting sound level to %d for %s", volume, self.serial)
        try:
            await self.api.set_sound_level(self.serial, volume)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set sound level for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting sound level: {err}") from err

    async def set_child_lock(self, value: bool) -> None:
        """Enable or disable hardware button (child) lock."""
        _LOGGER.debug("Setting hardware button lock to %s for %s", value, self.serial)
        try:
            await self.api.set_disable_hardware_button(self.serial, value)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set hardware button lock for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting hardware button lock: {err}") from err

    async def set_sleep_mode(self, value: bool) -> None:
        """Enable or disable sleep mode while preserving schedule/LED/sound fields."""
        payload: dict[str, Any] = {
            "enableSleepMode": bool(value),
            "sleepStartTime": self._get_field("sleepStartTime", ("getAttributeSetting", "dataRealInfo")),
            "sleepEndTime": self._get_field("sleepEndTime", ("getAttributeSetting", "dataRealInfo")),
        }
        for key in ("sleepModeType", "enableSleepLight", "enableSleepSound"):
            existing = self._get_field(key, ("getAttributeSetting", "dataRealInfo"))
            if existing is not None:
                payload[key] = existing
        try:
            await self.api.set_sleep_mode_setting(self.serial, payload)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set sleep mode for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting sleep mode: {err}") from err

    async def set_camera_switch(self, value: bool) -> None:
        """Turn the camera on or off."""
        await self._update_camera_setting(cameraSwitch=bool(value))

    async def set_resolution(self, value: str) -> None:
        """Set camera resolution (P1080 / P720)."""
        await self._update_camera_setting(resolution=value.upper())

    async def set_night_vision(self, value: str) -> None:
        """Set night vision mode (e.g. AUTO_BLACK_WHITE)."""
        mode = value.upper()
        await self._update_camera_setting(
            nightVisionMode=mode,
            nightVision=_night_vision_legacy_value(mode),
        )

    async def set_video_record_switch(self, value: bool) -> None:
        """Enable or disable local microSD video recording."""
        await self._update_camera_setting(videoRecordSwitch=bool(value))

    async def set_video_record_mode(self, value: str) -> None:
        """Set local video recording mode (CONTINUOUS / EVENT)."""
        await self._update_camera_setting(videoRecordMode=value.upper())

    async def set_cloud_video_record_switch(self, value: bool) -> None:
        """Enable or disable Cloud video recording."""
        await self._update_camera_setting(cloudVideoRecordSwitch=bool(value))

    async def set_feeding_video_switch(self, value: bool) -> None:
        """Enable or disable feeding-event video recording."""
        await self._update_camera_setting(feedingVideoSwitch=bool(value))

    async def set_video_watermark_switch(self, value: bool) -> None:
        """Enable or disable video watermark."""
        await self._update_camera_setting(videoWatermarkSwitch=bool(value))

    async def _update_camera_setting(self, **overrides: Any) -> None:
        payload = self._build_camera_setting_payload(**overrides)
        try:
            await self.api.set_camera_setting(self.serial, payload)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to update camera settings for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error updating camera settings: {err}") from err

    async def set_night_vision_sensitivity(self, value: str) -> None:
        """Set night vision trigger sensitivity (LOW / MEDIUM / HIGH)."""
        try:
            await self.api.set_night_vision_sensitivity(self.serial, value.upper())
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set night vision sensitivity for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting night vision sensitivity: {err}") from err

    async def _update_pc_camera_setting(self, **overrides: Any) -> None:
        payload = self._build_pc_camera_setting_payload(**overrides)
        try:
            await self.api.set_pc_camera_setting(self.serial, payload)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to update PC camera settings for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error updating PC camera settings: {err}") from err

    async def set_fill_light(self, value: bool) -> None:
        """Enable or disable camera white fill light via updatePCCameraSetting."""
        await self._update_pc_camera_setting(enableFillLight=bool(value))

    async def set_human_blur(self, value: bool) -> None:
        """Enable or disable human privacy blur via updatePCCameraSetting."""
        await self._update_pc_camera_setting(enableHumanBlur=bool(value))

    async def set_motion_sensitivity_level(self, value: float) -> None:
        """Set motion detection sensitivity level (0-10) via updatePCCameraSetting."""
        level = max(0, min(10, int(round(value))))
        await self._update_pc_camera_setting(motionSensitivityLevel=level)

    async def set_ai_detection_level(self, value: str) -> None:
        """Set AI detection sensitivity level (low='2', middle='1', high='0')."""
        level = _AI_THRESHOLD_OPTION_TO_LEVEL.get(str(value).strip().lower())
        if level is None:
            raise ValueError(f"Unsupported AI detection level: {value!r}")
        try:
            await self.api.set_ai_threshold_level(self.serial, det_level=level)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set AI detection level for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting AI detection level: {err}") from err

    async def set_ai_recognition_level(self, value: str) -> None:
        """Set AI pet recognition (ReID) sensitivity level (low='2', middle='1', high='0')."""
        level = _AI_THRESHOLD_OPTION_TO_LEVEL.get(str(value).strip().lower())
        if level is None:
            raise ValueError(f"Unsupported AI recognition level: {value!r}")
        try:
            await self.api.set_ai_threshold_level(self.serial, reid_level=level)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set AI recognition level for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting AI recognition level: {err}") from err

    async def set_ai_assistant(self, value: bool) -> None:
        """Enable or disable AI assistant on the device."""
        try:
            await self.api.set_ai_assistant(self.serial, bool(value))
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set AI assistant for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting AI assistant: {err}") from err

    async def set_pet_detection_switch(self, value: bool) -> None:
        """Enable or disable AI pet detection via updatePCCameraSetting."""
        await self._update_pc_camera_setting(petDetectionSwitch=bool(value))

    async def set_human_detection_switch(self, value: bool) -> None:
        """Enable or disable AI human detection via updatePCCameraSetting."""
        await self._update_pc_camera_setting(enableHumanDetection=bool(value))

    async def set_motion_detection_switch(self, value: bool) -> None:
        """Enable or disable motion detection."""
        await self._update_detection_setting(motionDetectionSwitch=bool(value))

    async def set_sound_detection_switch(self, value: bool) -> None:
        """Enable or disable sound detection."""
        await self._update_detection_setting(soundDetectionSwitch=bool(value))

    async def _update_detection_setting(self, **overrides: Any) -> None:
        payload = self._build_detection_setting_payload(**overrides)
        try:
            await self.api.set_detection_setting(self.serial, payload)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to update detection settings for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error updating detection settings: {err}") from err

    async def set_meal_call_switch(self, value: bool) -> None:
        """Enable or disable meal call voice playback while preserving count/triggers."""
        times = self._get_field("mealCallTimes", ("dataRealInfo", "realInfo"))
        apply_list = self._get_field("mealCallApply", ("dataRealInfo", "realInfo"))
        payload: dict[str, Any] = {
            "mealCallSwitch": bool(value),
            "mealCallTimes": int(times) if isinstance(times, int) and not isinstance(times, bool) else 2,
            "mealCallApply": apply_list if isinstance(apply_list, list) else ["PLAN", "MANUAL"],
        }
        try:
            await self.api.set_meal_call_setting(self.serial, payload)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set meal call switch for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting meal call switch: {err}") from err

    async def play_voice(self) -> None:
        """Play the meal call voice recording immediately."""
        try:
            await self.api.play_voice(self.serial)
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to play voice for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error playing voice: {err}") from err

    async def set_auto_upgrade(self, value: bool) -> None:
        """Enable or disable automatic firmware updates."""
        try:
            await self.api.set_ota_setting(self.serial, bool(value))
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set auto upgrade for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting auto upgrade: {err}") from err

    async def set_notifications_enabled(self, value: bool) -> None:
        """Enable or disable device push notifications while preserving quiet hours."""
        payload: dict[str, Any] = {
            "enableNotice": bool(value),
            "noticeStartTime": self._get_field("noticeStartTime", ("noticeSetting", "baseInfo")) or "",
            "noticeEndTime": self._get_field("noticeEndTime", ("noticeSetting", "baseInfo")) or "",
        }
        notice_type = self._get_field("noticeType", ("noticeSetting", "baseInfo"))
        if notice_type is not None:
            payload["noticeType"] = notice_type
        try:
            await self.api.set_notice_setting(self.serial, payload)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set notifications for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting notifications: {err}") from err

    async def set_feeding_plan(self, value: bool) -> None:
        """Switch between PLAN (True) and FREE (False) feeding modes."""
        if value:
            await self.set_plan_feeding_mode()
        else:
            await self.set_free_feeding_mode()

    async def set_free_feeding_mode(self) -> None:
        """Enable Free Feeding (Smart Feed) mode."""
        _LOGGER.debug("Enabling Free Feeding mode for %s", self.serial)
        try:
            await self.api.set_feeding_mode(self.serial, "FREE")
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to enable Free Feeding mode for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error enabling Free Feeding mode: {err}") from err

    async def set_plan_feeding_mode(self) -> None:
        """Switch back to schedule-based (Feeding Plan) mode."""
        _LOGGER.debug("Enabling Plan feeding mode for %s", self.serial)
        try:
            await self.api.set_feeding_mode(self.serial, "PLAN")
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to enable Plan feeding mode for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error enabling Plan feeding mode: {err}") from err

    async def set_free_feeding_per_grain(self, value: int) -> None:
        """Set Free Feeding per-feed amount (1..6 portions) without clobbering daily max."""
        if self.free_feeding_daily_max is None:
            raise PetLibroAPIError("Cannot update Free Feeding per-feed amount before daily max is loaded.")
        per_grain = max(1, min(6, int(value)))
        daily_max = max(per_grain, int(round(self.free_feeding_daily_max)))
        try:
            await self.api.set_free_feeding_setting(self.serial, per_grain, daily_max)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set free feeding per-grain for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting free feeding per-grain: {err}") from err

    async def set_free_feeding_daily_max(self, value: int) -> None:
        """Set Free Feeding daily max (1..32 portions) without clobbering per-grain."""
        if self.free_feeding_per_grain is None:
            raise PetLibroAPIError("Cannot update Free Feeding daily max before per-feed amount is loaded.")
        daily_max = max(1, min(32, int(value)))
        per_grain = min(daily_max, max(1, int(round(self.free_feeding_per_grain))))
        try:
            await self.api.set_free_feeding_setting(self.serial, per_grain, daily_max)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set free feeding daily max for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting free feeding daily max: {err}") from err

    async def set_free_feeding_leftover_weight(self, value: float) -> None:
        """Set Free Feeding leftover threshold (3..10 g)."""
        weight = max(3, min(10, int(round(value))))
        try:
            await self.api.set_free_feeding_param_setting(self.serial, free_leftover_weight=weight)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set free feeding leftover threshold for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting free feeding leftover threshold: {err}") from err

    async def feeding_plan_toggle(self, plan: dict) -> None:
        """Enable or disable a feeding plan via the calendar API."""
        execution_day = plan.get("executionDay") or self._today_execution_day()
        await self.api.feeding_plan_calendar_enable(
            self.serial,
            plan["id"],
            bool(plan.get("enable", True)),
            execution_day,
        )

    async def feeding_plan_delete(self, plan_id: int) -> None:
        """Remove a feeding plan via the calendar API."""
        existing = self.feeding_plan_data.get(str(plan_id), {})
        start_day = existing.get("executionDay") or self._today_execution_day()
        await self.api.feeding_plan_calendar_remove(self.serial, plan_id, start_day)

    async def feeding_plan_today_skip(self, plan_id: int, skip: bool) -> None:
        """Skip or un-skip a feeding plan for today via the calendar API."""
        await self.api.feeding_plan_calendar_enable(
            self.serial,
            plan_id,
            not skip,
            self._today_execution_day(),
        )

    async def feeding_plan_today_toggle_all(self, enable: bool) -> None:
        """Enable or disable all of today's calendar feeding plans."""
        today = self._today_execution_day()
        today_plans = self.feeding_plan_today_data.get("plans") or []
        for plan in today_plans:
            if isinstance(plan, dict) and (plan_id := plan.get("planId")):
                await self.api.feeding_plan_calendar_enable(self.serial, int(plan_id), enable, today)

    async def feeding_plan_add(self, plan: dict) -> None:
        """Create a new feeding plan via the calendar API."""
        await self.api.feeding_plan_calendar_create(
            self.serial, plan, self._today_execution_day()
        )

    async def feeding_plan_update(self, plan: dict) -> None:
        """Update an existing feeding plan via the calendar API."""
        await self.api.feeding_plan_calendar_update(
            self.serial, plan, self._today_execution_day()
        )

    async def set_cleaning_cycle(self, value: float) -> None:
        """Set the machine cleaning frequency in days."""
        frequency = int(round(value))
        try:
            await self.api.set_cleaning_cycle(self.serial, frequency, "MACHINE_CLEANING")
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set cleaning cycle for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting cleaning cycle: {err}") from err

    async def set_desiccant_cycle(self, value: float) -> None:
        """Set the desiccant replacement frequency in days."""
        frequency = int(round(value))
        try:
            await self.api.set_desiccant_cycle(self.serial, frequency, "DESICCANT")
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to set desiccant cycle for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error setting desiccant cycle: {err}") from err

    async def set_cleaning_reset(self) -> None:
        """Reset the machine cleaning counter."""
        try:
            await self.api.set_cleaning_reset(self.serial)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to trigger machine cleaning reset for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error triggering machine cleaning reset: {err}") from err

    async def set_desiccant_reset(self) -> None:
        """Reset the desiccant replacement counter."""
        try:
            await self.api.set_desiccant_reset(self.serial)
            await self.refresh()
        except aiohttp.ClientError as err:
            _LOGGER.error("Failed to trigger desiccant reset for %s: %s", self.serial, err)
            raise PetLibroAPIError(f"Error triggering desiccant reset: {err}") from err
