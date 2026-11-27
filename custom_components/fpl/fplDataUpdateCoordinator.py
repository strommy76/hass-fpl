"""Data Update Coordinator"""

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    StatisticData,
    StatisticMetaData,
)
from homeassistant.core import HomeAssistant
from homeassistant.components import recorder

from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .fplapi import FplApi
from .const import DOMAIN, CONF_ACCOUNTS

# FPL operates in Florida, which is in the Eastern timezone
FPL_TIMEZONE = ZoneInfo("America/New_York")

SCAN_INTERVAL = timedelta(seconds=1200)
# Anything more than 15 days may cause Cloudflare to block all of our requests.
HOURLY_USAGE_BACKFILL_DAYS = 15
HOURLY_USAGE_START_HOUR = 4
# Provisional: a day FPL has not completed after this many days is treated as
# permanently incomplete and its available hours are published. Observed
# completion lag is under one day (yesterday is complete by the afternoon);
# settle by measuring the longest lag before a day's closing reading appears.
INCOMPLETE_DAY_GRACE_DAYS = 2
# FPL rounds kwhActual, netDelivered and netReceived to 0.01 kWh, so
# delivered - received can differ from kwhActual by up to 3 x 0.005 kWh.
CHANNEL_TOLERANCE_KWH = 0.015

_LOGGER: logging.Logger = logging.getLogger(__package__)


def _fpl_read_time(read_time: datetime) -> datetime:
    """Return an FPL reading time in FPL's timezone."""
    if read_time.tzinfo is None:
        return read_time.replace(tzinfo=FPL_TIMEZONE)
    return read_time.astimezone(FPL_TIMEZONE)


def _is_hourly_day_complete(hourly: list, target_date: date) -> bool:
    """Return whether hourly data contains the day's closing interval."""
    expected_end = datetime.combine(
        target_date + timedelta(days=1), time.min, FPL_TIMEZONE
    )
    return any(
        (read_time := hour.get("readTime")) is not None
        and _fpl_read_time(read_time) == expected_end
        for hour in hourly
    )


def _hour_import_export(hour: dict) -> tuple[float, float] | None:
    """Return (imported, exported) kWh for one FPL hourly reading.

    Net-metered meters report delivered (import) and received (export)
    channels, which keep flow in both directions within one hour. Without
    them, kwhActual is signed net energy and is split on its sign.
    """
    net = hour.get("kwhActual")
    delivered = hour.get("netDelivered")
    received = hour.get("netReceived")
    if delivered is not None and received is not None:
        if net is None or abs(delivered - received - net) <= CHANNEL_TOLERANCE_KWH:
            return delivered, received
        _LOGGER.warning(
            "FPL hourly channels disagree with net usage, using net: "
            "readTime=%s delivered=%s received=%s kwhActual=%s",
            hour.get("readTime"),
            delivered,
            received,
            net,
        )
    if net is None:
        return None
    return max(net, 0.0), max(-net, 0.0)


class FplDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    def __init__(self, hass: HomeAssistant, client: FplApi) -> None:
        """Initialize."""
        self.api = client
        self.platforms = []

        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=SCAN_INTERVAL)

    async def _get_last_statistics(
        self, statistic_ids: list[str]
    ) -> dict[str, tuple[datetime, float]]:
        """Return the start and sum of the last published hour per statistic."""

        def _read():
            last = {}
            for statistic_id in statistic_ids:
                rows = get_last_statistics(
                    self.hass, 1, statistic_id, True, {"sum"}
                ).get(statistic_id)
                if rows:
                    last[statistic_id] = (
                        dt_util.utc_from_timestamp(rows[0]["start"]),
                        float(rows[0]["sum"] or 0.0),
                    )
            return last

        return await recorder.get_instance(self.hass).async_add_executor_job(_read)

    async def _publish_hourly_statistics(
        self, account: str, hourly: list, last: dict[str, tuple[datetime, float]]
    ) -> None:
        """Append hours after each statistic's last published hour.

        Published hours are never rewritten, so a partial or failed fetch
        cannot change history that is already in the recorder.
        """
        stat_id_usage = f"{DOMAIN}:{account}_hourly_usage"
        stat_id_cost = f"{DOMAIN}:{account}_hourly_cost"
        stat_id_return = f"{DOMAIN}:{account}_hourly_return"

        normalized = []
        for hour in hourly:
            read_time = hour.get("readTime")
            if read_time is None:
                continue
            read_time_utc = _fpl_read_time(read_time).astimezone(dt_util.UTC)
            read_time_utc = read_time_utc.replace(minute=0, second=0, microsecond=0)
            normalized.append((read_time_utc - timedelta(hours=1), hour))
        normalized.sort(key=lambda item: item[0])

        def _resume(statistic_id: str) -> tuple[datetime | None, float]:
            return last.get(statistic_id, (None, 0.0))

        usage_after, usage_sum = _resume(stat_id_usage)
        cost_after, cost_sum = _resume(stat_id_cost)
        return_after, return_sum = _resume(stat_id_return)

        cost_stats = []
        usage_stats = []
        return_stats = []
        for start, h in normalized:
            cost = h.get("billingCharged")
            if cost is not None and (cost_after is None or start > cost_after):
                cost_sum += cost
                cost_stats.append(StatisticData(start=start, sum=cost_sum, state=cost))

            energy = _hour_import_export(h)
            if energy is None:
                continue
            imported, exported = energy
            if usage_after is None or start > usage_after:
                usage_sum += imported
                usage_stats.append(
                    StatisticData(start=start, sum=usage_sum, state=imported)
                )
            if return_after is None or start > return_after:
                return_sum += exported
                return_stats.append(
                    StatisticData(start=start, sum=return_sum, state=exported)
                )

        if cost_stats:
            metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                source=DOMAIN,
                name=f"FPL {account} Hourly Cost",
                statistic_id=stat_id_cost,
                unit_class=None,
                unit_of_measurement="USD",
            )

            async_add_external_statistics(self.hass, metadata, cost_stats)

        if usage_stats:
            metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                source=DOMAIN,
                name=f"FPL {account} Hourly Usage",
                statistic_id=stat_id_usage,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement="kWh",
            )

            async_add_external_statistics(self.hass, metadata, usage_stats)

        # Only accounts that have ever returned energy get a return statistic.
        if return_stats and return_sum > 0:
            metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                source=DOMAIN,
                name=f"FPL {account} Hourly Return",
                statistic_id=stat_id_return,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement="kWh",
            )

            async_add_external_statistics(self.hass, metadata, return_stats)

    async def _async_update_data(self):
        try:
            data = await self.api.async_get_data()
            try:
                now = dt_util.now().astimezone(FPL_TIMEZONE)
                if now.hour < HOURLY_USAGE_START_HOUR:
                    return data

                yesterday = now.date() - timedelta(days=1)
                oldest = now.date() - timedelta(days=HOURLY_USAGE_BACKFILL_DAYS)

                for account in data.get(CONF_ACCOUNTS, []):
                    premise = data.get(account, {}).get("premise")
                    last = await self._get_last_statistics(
                        [
                            f"{DOMAIN}:{account}_hourly_usage",
                            f"{DOMAIN}:{account}_hourly_cost",
                            f"{DOMAIN}:{account}_hourly_return",
                        ]
                    )
                    # Resume on the day after the last published usage hour.
                    first = oldest
                    if usage_last := last.get(f"{DOMAIN}:{account}_hourly_usage"):
                        last_end = usage_last[0] + timedelta(hours=1)
                        first = max(oldest, last_end.astimezone(FPL_TIMEZONE).date())

                    target_dates = [
                        first + timedelta(days=offset)
                        for offset in range((yesterday - first).days + 1)
                    ]
                    all_hourly = []
                    for target_date in target_dates:
                        _LOGGER.debug(
                            "Fetching FPL hourly usage: account=%s premise=%s date=%s",
                            account,
                            premise,
                            target_date,
                        )
                        try:
                            hourly = await self.api.apiClient.get_hourly_usage(
                                account, premise, target_date
                            )
                        except Exception as error:
                            _LOGGER.error(
                                "FPL hourly request raised: account=%s date=%s error=%r",
                                account,
                                target_date,
                                error,
                            )
                            hourly = []
                        if not _is_hourly_day_complete(hourly, target_date):
                            if (
                                now.date() - target_date
                            ).days <= INCOMPLETE_DAY_GRACE_DAYS:
                                # Statistics are append-only and contiguous: a
                                # day FPL may still finish stops the run, and
                                # the next update resumes from it.
                                _LOGGER.debug(
                                    "FPL hourly day incomplete: account=%s date=%s readings=%d",
                                    account,
                                    target_date,
                                    len(hourly),
                                )
                                break
                            # Past the grace period the day will not complete:
                            # publish the hours it has rather than stall.
                            _LOGGER.warning(
                                "FPL hourly day still incomplete after %d days, "
                                "publishing %d available hours: account=%s date=%s",
                                INCOMPLETE_DAY_GRACE_DAYS,
                                len(hourly),
                                account,
                                target_date,
                            )
                        all_hourly.extend(hourly)
                        if len(target_dates) > 1:
                            await asyncio.sleep(1)

                    if all_hourly:
                        await self._publish_hourly_statistics(account, all_hourly, last)

                return data
            finally:
                logout = getattr(self.api, "logout", None)
                if logout is not None:
                    await logout()
        except Exception as exception:
            raise UpdateFailed() from exception
