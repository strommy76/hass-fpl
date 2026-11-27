"""Tests for FPL hourly statistics finalization."""

import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from custom_components.fpl import fplDataUpdateCoordinator as coordinator_module
from custom_components.fpl.const import CONF_ACCOUNTS
from custom_components.fpl.fplDataUpdateCoordinator import (
    FPL_TIMEZONE,
    HOURLY_USAGE_BACKFILL_DAYS,
    FplDataUpdateCoordinator,
)


def hourly_day(target_date: date, *, complete: bool) -> list[dict]:
    """Return representative FPL hourly data."""
    hours = 24 if complete else 23
    start = datetime.combine(target_date, datetime.min.time())
    return [
        {
            "readTime": start + timedelta(hours=hour),
            "kwhActual": 0.0 if hour == 21 else 1.0,
            "billingCharged": 0.1,
        }
        for hour in range(1, hours + 1)
    ]


class HourlyCompletionTests(unittest.TestCase):
    """Test FPL day completion detection."""

    def test_requires_closing_interval_but_allows_zero_usage(self):
        target_date = date(2026, 7, 26)
        is_complete = getattr(coordinator_module, "_is_hourly_day_complete", None)

        self.assertTrue(callable(is_complete), "completion helper is missing")
        self.assertFalse(
            is_complete(hourly_day(target_date, complete=False), target_date)
        )
        self.assertTrue(
            is_complete(hourly_day(target_date, complete=True), target_date)
        )


UTC = coordinator_module.dt_util.UTC


def hour(read_hour, kwh, cost=0.1, delivered=None, received=None, day=26):
    """Return one FPL hourly reading ending at read_hour on 2026-07-<day>."""
    row = {
        "readTime": datetime(2026, 7, day, read_hour),
        "kwhActual": kwh,
        "billingCharged": cost,
    }
    if delivered is not None:
        row["netDelivered"] = delivered
        row["netReceived"] = received
    return row


async def publish(hourly, last=None):
    """Publish hourly rows and return {statistic_id: (metadata, rows)}."""
    coordinator = object.__new__(FplDataUpdateCoordinator)
    coordinator.hass = object()
    with patch.object(
        coordinator_module, "async_add_external_statistics"
    ) as add_statistics:
        await coordinator._publish_hourly_statistics("account", hourly, last or {})
    return {
        call.args[1]["statistic_id"]: (call.args[1], call.args[2])
        for call in add_statistics.call_args_list
    }


def states(published, statistic_id):
    return [row["state"] for row in published[statistic_id][1]]


def sums(published, statistic_id):
    return [round(row["sum"], 4) for row in published[statistic_id][1]]


class HourImportExportTests(unittest.TestCase):
    """Test the per-hour import/export source selection."""

    def test_uses_meter_channels_for_mixed_hour(self):
        # Observed 2026-11-12 14:00: 0.54 in, 2.52 out, net -1.98.
        self.assertEqual(
            coordinator_module._hour_import_export(
                {"kwhActual": -1.98, "netDelivered": 0.54, "netReceived": 2.52}
            ),
            (0.54, 2.52),
        )

    def test_splits_net_on_sign_without_channels(self):
        split = coordinator_module._hour_import_export
        self.assertEqual(split({"kwhActual": 1.5}), (1.5, 0.0))
        self.assertEqual(split({"kwhActual": -2.0}), (0.0, 2.0))

    def test_falls_back_to_net_when_channels_disagree(self):
        # Zero-filled channels on an hour with real usage must not erase it.
        self.assertEqual(
            coordinator_module._hour_import_export(
                {"kwhActual": 1.5, "netDelivered": 0.0, "netReceived": 0.0}
            ),
            (1.5, 0.0),
        )

    def test_accepts_channel_rounding_within_tolerance(self):
        # Observed 2026-11-12 09:00: 2.79 - 0.14 = 2.65 vs kwhActual 2.66.
        self.assertEqual(
            coordinator_module._hour_import_export(
                {"kwhActual": 2.66, "netDelivered": 2.79, "netReceived": 0.14}
            ),
            (2.79, 0.14),
        )


class HourlyPublishingTests(unittest.IsolatedAsyncioTestCase):
    """Test append-only publishing of hourly statistics."""

    async def test_first_publish_starts_sums_at_zero(self):
        published = await publish(
            [hour(11, 1.5, 0.2), hour(12, -1.98, 0.02, 0.54, 2.52), hour(13, 0.0)]
        )

        self.assertEqual(
            set(published),
            {
                "fpl:account_hourly_usage",
                "fpl:account_hourly_cost",
                "fpl:account_hourly_return",
            },
        )
        for metadata, _rows in published.values():
            self.assertIs(
                metadata["mean_type"], coordinator_module.StatisticMeanType.NONE
            )
        self.assertEqual(
            published["fpl:account_hourly_return"][0]["unit_class"],
            coordinator_module.EnergyConverter.UNIT_CLASS,
        )
        self.assertIsNone(published["fpl:account_hourly_cost"][0]["unit_class"])
        self.assertEqual(
            states(published, "fpl:account_hourly_usage"), [1.5, 0.54, 0.0]
        )
        self.assertEqual(sums(published, "fpl:account_hourly_usage"), [1.5, 2.04, 2.04])
        self.assertEqual(
            states(published, "fpl:account_hourly_return"), [0.0, 2.52, 0.0]
        )
        self.assertEqual(sums(published, "fpl:account_hourly_cost"), [0.2, 0.22, 0.32])

    async def test_appends_only_hours_after_last_published_hour(self):
        last_start = datetime(2026, 7, 26, 15, tzinfo=UTC)  # 11:00-12:00 EDT
        published = await publish(
            [hour(11, 9.0), hour(12, 9.0), hour(13, 2.0), hour(14, -1.0)],
            {
                "fpl:account_hourly_usage": (last_start, 100.0),
                "fpl:account_hourly_cost": (last_start, 50.0),
                "fpl:account_hourly_return": (last_start, 10.0),
            },
        )

        # Hours ending 11:00 and 12:00 are already published and untouched.
        self.assertEqual(states(published, "fpl:account_hourly_usage"), [2.0, 0.0])
        self.assertEqual(sums(published, "fpl:account_hourly_usage"), [102.0, 102.0])
        self.assertEqual(sums(published, "fpl:account_hourly_return"), [10.0, 11.0])
        self.assertEqual(sums(published, "fpl:account_hourly_cost"), [50.1, 50.2])

    async def test_no_return_statistic_for_accounts_that_never_exported(self):
        published = await publish([hour(11, 1.0), hour(12, 2.0)])

        self.assertNotIn("fpl:account_hourly_return", published)

    async def test_keeps_return_series_continuous_on_days_without_export(self):
        last_start = datetime(2026, 7, 26, 15, tzinfo=UTC)
        published = await publish(
            [hour(13, 1.0)],
            {"fpl:account_hourly_return": (last_start, 10.0)},
        )

        self.assertEqual(sums(published, "fpl:account_hourly_return"), [10.0])


class HourlySchedulingTests(unittest.IsolatedAsyncioTestCase):
    """Test which days are fetched and published."""

    def make_coordinator(self, hourly_response, last=None):
        coordinator = object.__new__(FplDataUpdateCoordinator)
        coordinator.api = SimpleNamespace(
            async_get_data=AsyncMock(
                return_value={
                    CONF_ACCOUNTS: ["123"],
                    "123": {"premise": "premise"},
                }
            ),
            apiClient=SimpleNamespace(get_hourly_usage=AsyncMock()),
        )
        coordinator.api.apiClient.get_hourly_usage.side_effect = hourly_response
        coordinator._publish_hourly_statistics = AsyncMock()
        coordinator._get_last_statistics = AsyncMock(return_value=last or {})
        return coordinator

    async def run_update(self, coordinator, now=datetime(2026, 7, 27, 4)):
        with (
            patch.object(
                coordinator_module.dt_util,
                "now",
                return_value=now.replace(tzinfo=FPL_TIMEZONE),
            ),
            patch.object(coordinator_module.asyncio, "sleep", new=AsyncMock()),
        ):
            await coordinator._async_update_data()

    def fetched_dates(self, coordinator):
        return [
            call.args[2]
            for call in coordinator.api.apiClient.get_hourly_usage.await_args_list
        ]

    async def test_backfills_window_when_nothing_published(self):
        today = date(2026, 7, 27)
        coordinator = self.make_coordinator(
            lambda _account, _premise, target: hourly_day(target, complete=True)
        )

        await self.run_update(coordinator)

        self.assertEqual(
            self.fetched_dates(coordinator),
            [
                today - timedelta(days=offset)
                for offset in range(HOURLY_USAGE_BACKFILL_DAYS, 0, -1)
            ],
        )
        self.assertEqual(
            len(coordinator._publish_hourly_statistics.await_args.args[1]),
            HOURLY_USAGE_BACKFILL_DAYS * 24,
        )

    async def test_resumes_after_last_published_day(self):
        # Last published hour 23:00-24:00 EDT on 07-24 starts 03:00 UTC 07-25.
        last_start = datetime(2026, 7, 25, 3, tzinfo=UTC)
        coordinator = self.make_coordinator(
            lambda _account, _premise, target: hourly_day(target, complete=True),
            {"fpl:123_hourly_usage": (last_start, 1.0)},
        )

        await self.run_update(coordinator)

        self.assertEqual(
            self.fetched_dates(coordinator), [date(2026, 7, 25), date(2026, 7, 26)]
        )

    async def test_up_to_date_fetches_nothing(self):
        last_start = datetime(2026, 7, 27, 3, tzinfo=UTC)  # end of 07-26 EDT
        coordinator = self.make_coordinator(
            lambda *_: self.fail("should not fetch"),
            {"fpl:123_hourly_usage": (last_start, 1.0)},
        )

        await self.run_update(coordinator)

        coordinator._publish_hourly_statistics.assert_not_awaited()

    async def test_incomplete_day_stops_run_and_next_update_resumes_it(self):
        last_start = datetime(2026, 7, 24, 3, tzinfo=UTC)  # end of 07-23 EDT
        incomplete = {date(2026, 7, 25)}

        def response(_account, _premise, target):
            complete = target not in incomplete
            incomplete.discard(target)
            return hourly_day(target, complete=complete)

        coordinator = self.make_coordinator(
            response, {"fpl:123_hourly_usage": (last_start, 1.0)}
        )

        await self.run_update(coordinator)
        # 07-24 is published; 07-25 is incomplete, so 07-26 is not fetched.
        self.assertEqual(
            self.fetched_dates(coordinator), [date(2026, 7, 24), date(2026, 7, 25)]
        )
        self.assertEqual(
            len(coordinator._publish_hourly_statistics.await_args.args[1]), 24
        )

        coordinator.api.apiClient.get_hourly_usage.reset_mock()
        coordinator._get_last_statistics.return_value = {
            "fpl:123_hourly_usage": (datetime(2026, 7, 25, 3, tzinfo=UTC), 2.0)
        }
        await self.run_update(coordinator)
        self.assertEqual(
            self.fetched_dates(coordinator), [date(2026, 7, 25), date(2026, 7, 26)]
        )

    async def test_resumes_correctly_in_standard_time(self):
        # Last published hour 23:00-24:00 EST on 11-24 starts 04:00 UTC 11-25.
        last_start = datetime(2026, 11, 25, 4, tzinfo=UTC)
        coordinator = self.make_coordinator(
            lambda _account, _premise, target: hourly_day(target, complete=True),
            {"fpl:123_hourly_usage": (last_start, 1.0)},
        )

        await self.run_update(coordinator, now=datetime(2026, 11, 27, 4))

        self.assertEqual(
            self.fetched_dates(coordinator), [date(2026, 11, 25), date(2026, 11, 26)]
        )

    async def test_publishes_available_hours_of_day_past_grace_period(self):
        last_start = datetime(2026, 7, 22, 3, tzinfo=UTC)  # end of 07-21 EDT
        stale = date(2026, 7, 22)
        coordinator = self.make_coordinator(
            lambda _account, _premise, target: hourly_day(
                target, complete=target != stale
            ),
            {"fpl:123_hourly_usage": (last_start, 1.0)},
        )

        await self.run_update(coordinator)

        self.assertEqual(
            self.fetched_dates(coordinator),
            [date(2026, 7, day) for day in range(22, 27)],
        )
        self.assertEqual(
            len(coordinator._publish_hourly_statistics.await_args.args[1]),
            23 + 4 * 24,
        )


if __name__ == "__main__":
    unittest.main()
