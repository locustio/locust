import locust
from locust import HttpUser, TaskSet, User, __version__, constant, task
from locust.env import Environment
from locust.rpc.protocol import Message
from locust.stats import (
    PERCENTILES_TO_REPORT,
    STATS_NAME_WIDTH,
    STATS_TYPE_WIDTH,
    CachedResponseTimes,
    RequestStats,
    StatsCSVFileWriter,
    StatsEntry,
    StatsError,
    bucket_response_time,
    diff_response_time_dicts,
    get_readable_percentiles,
    setup_distributed_stats_event_listeners,
    stats_history,
)
from locust.test.test_runners import mocked_rpc
from locust.test.testcases import LocustTestCase, WebserverTestCase
from locust.user.inspectuser import _get_task_ratio

import csv
import json
import os
import re
import tempfile
import time
import unittest
from io import StringIO
from unittest import mock

import gevent

_TEST_CSV_STATS_INTERVAL_SEC = 0.2
_TEST_CSV_STATS_INTERVAL_WAIT_SEC = _TEST_CSV_STATS_INTERVAL_SEC + 0.1

_TEST_PERCENTILES_TO_CHART_MANY = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
_TEST_PERCENTILES_TOO_HIGH = [1.5, 2.95]
_TEST_PERCENTILES_WRONG_TYPE = ["a", "b"]


def _write_csv_files(environment, stats_base_name, full_history=False):
    """Spawn CVS writer and exit loop after first iteration."""
    stats_writer = StatsCSVFileWriter(environment, PERCENTILES_TO_REPORT, stats_base_name, full_history=full_history)
    greenlet = gevent.spawn(stats_writer)
    gevent.sleep(_TEST_CSV_STATS_INTERVAL_WAIT_SEC)
    gevent.kill(greenlet)
    stats_writer.close_files()


class TestStatsValidation(unittest.TestCase):
    def test_stats_validation_normal_no_return_exit(self):
        assert locust.stats.validate_stats_configuration() is None

    @mock.patch("locust.stats.PERCENTILES_TO_CHART", new=_TEST_PERCENTILES_TO_CHART_MANY)
    def test_stats_validation_fail_on_too_many_percentiles_to_chart(self):
        out = StringIO()
        with mock.patch("sys.stderr", new=out):
            with self.assertRaises(SystemExit) as error:
                locust.stats.validate_stats_configuration()
        out.seek(0)
        stderr = out.read()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("should be a maximum of 6 parameters", stderr)

    @mock.patch("locust.stats.PERCENTILES_TO_CHART", new=_TEST_PERCENTILES_TOO_HIGH)
    def test_stats_validation_fail_on_too_high_chart_value(self):
        out = StringIO()
        with mock.patch("sys.stderr", new=out):
            with self.assertRaises(SystemExit) as error:
                locust.stats.validate_stats_configuration()
        out.seek(0)
        stderr = out.read()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("value between. 0 < percentile < 1 Eg 0.95", stderr)

    @mock.patch("locust.stats.PERCENTILES_TO_STATISTICS", new=_TEST_PERCENTILES_TOO_HIGH)
    def test_stats_validation_fail_on_too_high_statistic_value(self):
        out = StringIO()
        with mock.patch("sys.stderr", new=out):
            with self.assertRaises(SystemExit) as error:
                locust.stats.validate_stats_configuration()
        out.seek(0)
        stderr = out.read()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("value between. 0 < percentile < 1 Eg 0.95", stderr)

    @mock.patch("locust.stats.PERCENTILES_TO_CHART", new=_TEST_PERCENTILES_WRONG_TYPE)
    def test_stats_validation_fail_on_wrong_type_chart_value(self):
        out = StringIO()
        with mock.patch("sys.stderr", new=out):
            with self.assertRaises(SystemExit) as error:
                locust.stats.validate_stats_configuration()
        out.seek(0)
        stderr = out.read()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("need to be float", stderr)

    @mock.patch("locust.stats.PERCENTILES_TO_STATISTICS", new=_TEST_PERCENTILES_WRONG_TYPE)
    def test_stats_validation_fail_on_wrong_type_statistic_value(self):
        out = StringIO()
        with mock.patch("sys.stderr", new=out):
            with self.assertRaises(SystemExit) as error:
                locust.stats.validate_stats_configuration()
        out.seek(0)
        stderr = out.read()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("need to be float", stderr)


class TestRequestStats(unittest.TestCase):
    def setUp(self):
        locust.stats.PERCENTILES_TO_REPORT = PERCENTILES_TO_REPORT
        self.stats = RequestStats()

        def log(response_time, size):
            self.stats.log_request("GET", "test_entry", response_time, size)

        def log_error(exc):
            self.stats.log_error("GET", "test_entry", exc)

        log(45, 1)
        log(135, 1)
        log(44, 1)
        log(None, 1)
        log_error(Exception("dummy fail"))
        log_error(Exception("dummy fail"))
        log(375, 1)
        log(601, 1)
        log(35, 1)
        log(79, 1)
        log(None, 1)
        log_error(Exception("dummy fail"))
        self.s = self.stats.entries[("test_entry", "GET")]

    def test_percentile(self):
        s = StatsEntry(self.stats, "percentile_test", "GET")
        for x in range(100):
            s.log(x, 0)

        self.assertEqual(s.get_response_time_percentile(0.5), 50)
        self.assertEqual(s.get_response_time_percentile(0.6), 60)
        self.assertEqual(s.get_response_time_percentile(0.95), 95)

    def test_percentile_with_none_response_times(self):
        s = StatsEntry(self.stats, "percentile_test", "GET")
        for x in range(100):
            s.log(x, 0)
        for _ in range(100):
            s.log(None, 0)

        self.assertEqual(s.get_response_time_percentile(0.5), 50)
        self.assertEqual(s.get_response_time_percentile(0.6), 60)
        self.assertEqual(s.get_response_time_percentile(0.95), 95)

    def test_median(self):
        self.assertEqual(self.s.median_response_time, 79)

    def test_median_matches_p50_for_even_samples(self):
        s = StatsEntry(self.stats, "median_p50", "GET")
        s.log(100, 0)
        s.log(200, 0)
        self.assertEqual(s.median_response_time, 200)
        self.assertEqual(s.median_response_time, s.get_response_time_percentile(0.5))

    def test_median_out_of_min_max_bounds(self):
        s = StatsEntry(self.stats, "median_test", "GET")
        s.log(6034, 0)
        self.assertEqual(s.median_response_time, 6034)
        s.reset()
        s.log(6099, 0)
        self.assertEqual(s.median_response_time, 6099)

    def test_total_rps(self):
        self.stats.log_request("GET", "other_endpoint", 1337, 1337)
        s2 = self.stats.entries[("other_endpoint", "GET")]
        s2.start_time = 2.0
        s2.last_request_timestamp = 6.0
        self.s.start_time = 1.0
        self.s.last_request_timestamp = 4.0
        self.stats.total.start_time = 1.0
        self.stats.total.last_request_timestamp = 6.0
        self.assertEqual(self.s.total_rps, 9 / 5.0)
        self.assertAlmostEqual(s2.total_rps, 1 / 5.0)
        self.assertEqual(self.stats.total.total_rps, 10 / 5.0)

    def test_rps_less_than_one_second(self):
        s = StatsEntry(self.stats, "percentile_test", "GET")
        for i in range(10):
            s.log(i, 0)
        self.assertGreater(s.total_rps, 10)

    def test_current_rps(self):
        self.stats.total.last_request_timestamp = int(time.time()) + 4
        self.assertEqual(self.s.current_rps, 4.5)

        self.stats.total.last_request_timestamp = int(time.time()) + 25
        self.assertEqual(self.s.current_rps, 0)

    def test_current_fail_per_sec(self):
        self.stats.total.last_request_timestamp = int(time.time()) + 4
        self.assertEqual(self.s.current_fail_per_sec, 1.5)

        self.stats.total.last_request_timestamp = int(time.time()) + 12
        self.assertEqual(self.s.current_fail_per_sec, 0.3)

        self.stats.total.last_request_timestamp = int(time.time()) + 25
        self.assertEqual(self.s.current_fail_per_sec, 0)

    @mock.patch("locust.stats.time")
    def test_current_rates_during_idle_period(self, clock):
        clock.time.return_value = 100
        stats = RequestStats()
        stats.log_request("GET", "/a", 10, 0)
        stats.log_error("GET", "/a", "failed")
        clock.time.return_value = 104
        stats.log_request("GET", "/b", 10, 0)

        # The two most recent seconds are excluded, even when no new requests arrive.
        clock.time.return_value = 106
        self.assertEqual(stats.total.current_rps, 1 / 4)
        clock.time.return_value = 107
        self.assertEqual(stats.total.current_rps, 2 / 5)
        self.assertEqual(stats.total.current_fail_per_sec, 1 / 5)

        clock.time.return_value = 113
        self.assertEqual(stats.get("/a", "GET").current_rps, 0)
        self.assertEqual(stats.get("/b", "GET").current_rps, 1 / 10)
        self.assertEqual(stats.total.current_rps, 1 / 10)
        self.assertEqual(stats.total.current_fail_per_sec, 0)

        clock.time.return_value = 117
        self.assertEqual(stats.total.current_rps, 0)
        self.assertEqual(stats.last_request_timestamp, 104)
        self.assertEqual(stats.total.total_rps, 2 / 4)
        self.assertEqual(stats.total.total_fail_per_sec, 1 / 4)

    @mock.patch("locust.stats.time")
    def test_current_rates_after_delayed_worker_report(self, clock):
        clock.time.return_value = 100
        worker = RequestStats(use_response_times_cache=False)
        worker.log_request("GET", "/", 10, 0)
        worker.log_error("GET", "/", "failed")
        clock.time.return_value = 104
        worker.log_request("GET", "/", 10, 0)

        # The master's clock may be ahead of the worker's request timestamps.
        clock.time.return_value = 200
        env = Environment()
        setup_distributed_stats_event_listeners(env.events, env.stats)
        env.events.worker_report.fire(
            client_id="worker",
            data={"stats": worker.serialize_stats(), "stats_total": worker.total.get_stripped_report(), "errors": {}},
        )
        self.assertEqual(env.stats.total.current_rps, 1 / 2)
        self.assertEqual(env.stats.total.current_fail_per_sec, 1 / 2)

        # A report without any new requests must not restart the window.
        clock.time.return_value = 212
        env.events.worker_report.fire(
            client_id="worker", data={"stats": [], "stats_total": worker.total.serialize(), "errors": {}}
        )
        clock.time.return_value = 213
        self.assertEqual(env.stats.total.current_rps, 0)
        self.assertEqual(env.stats.get("/", "GET").current_fail_per_sec, 0)
        self.assertEqual(env.stats.last_request_timestamp, 104)

    def test_num_reqs_fails(self):
        self.assertEqual(self.s.num_requests, 9)
        self.assertEqual(self.s.num_failures, 3)

    def test_avg(self):
        self.assertEqual(self.s.avg_response_time, 187.71428571428572)

    def test_total_content_length(self):
        self.assertEqual(self.s.total_content_length, 9)

    def test_reset(self):
        self.s.reset()
        self.s.log(756, 0)
        self.s.log_error(Exception("dummy fail after reset"))
        self.s.log(85, 0)

        self.assertGreater(self.s.total_rps, 2)
        self.assertEqual(self.s.num_requests, 2)
        self.assertEqual(self.s.num_failures, 1)
        self.assertEqual(self.s.avg_response_time, 420.5)
        self.assertEqual(self.s.median_response_time, 756)
        self.assertNotEqual(None, self.s.last_request_timestamp)
        self.s.reset()
        self.assertEqual(None, self.s.last_request_timestamp)

    def test_avg_only_none(self):
        self.s.reset()
        self.s.log(None, 123)
        self.assertEqual(self.s.avg_response_time, 0)
        self.assertEqual(self.s.median_response_time, 0)
        self.assertEqual(self.s.get_response_time_percentile(0.5), 0)

    def test_reset_min_response_time(self):
        self.s.reset()
        self.s.log(756, 0)
        self.assertEqual(756, self.s.min_response_time)

    def test_aggregation(self):
        s1 = StatsEntry(self.stats, "aggregate me!", "GET")
        s1.log(12, 0)
        s1.log(12, 0)
        s1.log(38, 0)
        s1.log_error("Dummy exception")

        s2 = StatsEntry(self.stats, "aggregate me!", "GET")
        s2.log_error("Dummy exception")
        s2.log_error("Dummy exception")
        s2.log(12, 0)
        s2.log(99, 0)
        s2.log(14, 0)
        s2.log(55, 0)
        s2.log(38, 0)
        s2.log(55, 0)
        s2.log(97, 0)

        s = StatsEntry(self.stats, "GET", "")
        s.extend(s1)
        s.extend(s2)

        self.assertEqual(s.num_requests, 10)
        self.assertEqual(s.num_failures, 3)
        self.assertEqual(s.median_response_time, 38)
        self.assertEqual(s.avg_response_time, 43.2)

    def test_aggregation_with_rounding(self):
        s1 = StatsEntry(self.stats, "round me!", "GET")
        s1.log(122, 0)  # (rounded 120) min
        s1.log(992, 0)  # (rounded 990) max
        s1.log(142, 0)  # (rounded 140)
        s1.log(552, 0)  # (rounded 550)
        s1.log(557, 0)  # (rounded 560)
        s1.log(387, 0)  # (rounded 390)
        s1.log(557, 0)  # (rounded 560)
        s1.log(977, 0)  # (rounded 980)

        self.assertEqual(s1.num_requests, 8)
        self.assertEqual(s1.median_response_time, 560)
        self.assertEqual(s1.avg_response_time, 535.75)
        self.assertEqual(s1.min_response_time, 122)
        self.assertEqual(s1.max_response_time, 992)

    def test_aggregation_with_decimal_rounding(self):
        s1 = StatsEntry(self.stats, "round me!", "GET")
        s1.log(1.1, 0)
        s1.log(1.99, 0)
        s1.log(3.1, 0)
        self.assertEqual(s1.num_requests, 3)
        self.assertEqual(s1.median_response_time, 2)
        self.assertEqual(s1.avg_response_time, (1.1 + 1.99 + 3.1) / 3)
        self.assertEqual(s1.min_response_time, 1.1)
        self.assertEqual(s1.max_response_time, 3.1)

    def test_aggregation_min_response_time(self):
        s1 = StatsEntry(self.stats, "min", "GET")
        s1.log(10, 0)
        self.assertEqual(10, s1.min_response_time)
        s2 = StatsEntry(self.stats, "min", "GET")
        s1.extend(s2)
        self.assertEqual(10, s1.min_response_time)

    def test_aggregation_last_request_timestamp(self):
        s1 = StatsEntry(self.stats, "r", "GET")
        s2 = StatsEntry(self.stats, "r", "GET")
        s1.extend(s2)
        self.assertEqual(None, s1.last_request_timestamp)
        s1 = StatsEntry(self.stats, "r", "GET")
        s2 = StatsEntry(self.stats, "r", "GET")
        s1.last_request_timestamp = 666
        s1.extend(s2)
        self.assertEqual(666, s1.last_request_timestamp)
        s1 = StatsEntry(self.stats, "r", "GET")
        s2 = StatsEntry(self.stats, "r", "GET")
        s2.last_request_timestamp = 666
        s1.extend(s2)
        self.assertEqual(666, s1.last_request_timestamp)
        s1 = StatsEntry(self.stats, "r", "GET")
        s2 = StatsEntry(self.stats, "r", "GET")
        s1.last_request_timestamp = 666
        s1.last_request_timestamp = 700
        s1.extend(s2)
        self.assertEqual(700, s1.last_request_timestamp)

    def test_readable_percentiles(self):
        self.assertEqual(
            get_readable_percentiles([0.5, 0.95, 0.999, 0.9999, 1.0]),
            ["50%", "95%", "99.9%", "99.99%", "100%"],
        )

    def test_readable_percentiles_whole_number_with_float_error(self):
        # these are not exactly whole numbers when multiplied by 100 (e.g. 0.57 * 100 == 56.99999999999999)
        self.assertEqual(
            get_readable_percentiles([0.07, 0.29, 0.55, 0.57]),
            ["7%", "29%", "55%", "57%"],
        )

    def test_percentile_rounded_down(self):
        s1 = StatsEntry(self.stats, "rounding down!", "GET")
        s1.log(122, 0)  # rounded 120, which is below the min
        actual_percentile = s1.percentile().split()

        self.assertEqual(actual_percentile, ["GET", "rounding", "down!"] + ["122"] * len(PERCENTILES_TO_REPORT) + ["1"])

    def test_percentile_rounded_up(self):
        s2 = StatsEntry(self.stats, "rounding up!", "GET")
        s2.log(127, 0)  # rounded 130, which is above the max
        actual_percentile = s2.percentile().split()
        self.assertEqual(actual_percentile, ["GET", "rounding", "up!"] + ["127"] * len(PERCENTILES_TO_REPORT) + ["1"])

    def test_percentile_within_min_max_bounds(self):
        s = StatsEntry(self.stats, "percentile_bounds", "GET")
        for _ in range(99):
            s.log(1020, 0)  # rounded 1000, which is below the min
        s.log(1460, 0)  # rounded 1500, which is above the max

        self.assertEqual(s.get_response_time_percentile(0.5), 1020)
        self.assertEqual(s.get_response_time_percentile(0.95), 1020)
        self.assertEqual(s.get_response_time_percentile(0.99), 1460)
        self.assertEqual(s.get_response_time_percentile(1.0), 1460)
        self.assertEqual(s.median_response_time, s.get_response_time_percentile(0.5))

    def test_custom_percentile_list(self):
        s = StatsEntry(self.stats, "custom_percentiles", "GET")
        custom_percentile_list = [0.50, 0.90, 0.95, 0.99]
        locust.stats.PERCENTILES_TO_REPORT = custom_percentile_list
        s.log(150, 0)
        actual_percentile = s.percentile().split()
        self.assertEqual(
            actual_percentile, ["GET", "custom_percentiles"] + ["150"] * len(custom_percentile_list) + ["1"]
        )

    def test_error_grouping(self):
        # reset stats
        self.stats = RequestStats()

        self.stats.log_error("GET", "/some-path", Exception("Exception!"))
        self.stats.log_error("GET", "/some-path", Exception("Exception!"))

        self.assertEqual(1, len(self.stats.errors))
        self.assertEqual(2, list(self.stats.errors.values())[0].occurrences)

        self.stats.log_error("GET", "/some-path", Exception("Another exception!"))
        self.stats.log_error("GET", "/some-path", Exception("Another exception!"))
        self.stats.log_error("GET", "/some-path", Exception("Third exception!"))
        self.assertEqual(3, len(self.stats.errors))

    def test_error_grouping_errors_with_memory_addresses(self):
        # reset stats
        self.stats = RequestStats()

        class Dummy:
            pass

        self.stats.log_error("GET", "/", Exception(f"Error caused by {Dummy()!r}"))
        self.assertEqual(1, len(self.stats.errors))

    def test_error_first_seen_and_last_seen(self):
        self.stats = RequestStats()

        before = time.time()
        self.stats.log_error("GET", "/some-path", Exception("Exception!"))
        error = list(self.stats.errors.values())[0]
        first_seen = error.first_seen
        self.assertIsNotNone(first_seen)
        self.assertIsNotNone(error.last_seen)
        self.assertGreaterEqual(first_seen, before)
        self.assertEqual(first_seen, error.last_seen)

        # last_seen advances on subsequent occurrences while first_seen stays
        time.sleep(0.01)
        self.stats.log_error("GET", "/some-path", Exception("Exception!"))
        self.assertEqual(first_seen, error.first_seen)
        self.assertGreater(error.last_seen, first_seen)

    def test_error_master_merge_extends_first_and_last_seen(self):
        master_stats = RequestStats()
        env = Environment()
        setup_distributed_stats_event_listeners(env.events, master_stats)

        error = Exception("boom")
        key = StatsError.create_key("GET", "/x", error)
        worker_a = StatsError("GET", "/x", error, occurrences=2, first_seen=100.0, last_seen=110.0).serialize()
        worker_b = StatsError("GET", "/x", error, occurrences=3, first_seen=90.0, last_seen=120.0).serialize()
        empty_total = StatsEntry(master_stats, "", "").serialize()

        env.events.worker_report.fire(
            client_id="a", data={"stats": [], "stats_total": empty_total, "errors": {key: worker_a}}
        )
        env.events.worker_report.fire(
            client_id="b", data={"stats": [], "stats_total": empty_total, "errors": {key: worker_b}}
        )

        merged = master_stats.errors[key]
        self.assertEqual(merged.occurrences, 5)
        self.assertEqual(merged.first_seen, 90.0)
        self.assertEqual(merged.last_seen, 120.0)

    def test_serialize_through_message(self):
        """
        Serialize a RequestStats instance, then serialize it through a Message,
        and unserialize the whole thing again. This is done "IRL" when stats are sent
        from workers to master.
        """
        s1 = StatsEntry(self.stats, "test", "GET")
        s1.log(10, 0)
        s1.log(20, 0)
        s1.log(40, 0)
        u1 = StatsEntry.unserialize(s1.serialize(), self.stats)

        data = Message.unserialize(Message("dummy", s1.serialize(), "none").serialize()).data
        u1 = StatsEntry.unserialize(data, self.stats)

        self.assertEqual(20, u1.median_response_time)


class TestStatsPrinting(LocustTestCase):
    def setUp(self):
        super().setUp()

        self.stats = RequestStats()
        for i in range(100):
            for method, name, freq in [
                (
                    "GET",
                    "test_entry",
                    5,
                ),
                (
                    "DELETE",
                    "test" * int((STATS_NAME_WIDTH - STATS_TYPE_WIDTH + 4) / len("test")),
                    3,
                ),
            ]:
                self.stats.log_request(method, name, i, 2000 + i)
                if i % freq == 0:
                    self.stats.log_error(method, name, RuntimeError(f"{method} error"))

    def test_print_percentile_stats(self):
        locust.stats.print_percentile_stats(self.stats)
        info = self.mocked_log.info
        self.assertEqual(8, len(info))
        self.assertEqual("Response time percentiles (approximated)", info[0])
        # check that headline contains same number of column as the value rows
        headlines = info[1].replace("# reqs", "#reqs").split()
        self.assertEqual(len(headlines), len(info[3].split()))
        self.assertEqual(len(headlines) - 1, len(info[-2].split()))  # Aggregated, no "Type"
        self.assertEqual(info[2], info[-3])  # table ascii separators

    def test_print_stats(self):
        locust.stats.print_stats(self.stats)
        info = self.mocked_log.info
        self.assertEqual(7, len(info))

        headlines = info[0].replace("# ", "#").split()

        # check number of columns in separator
        self.assertEqual(len(headlines), len(info[1].split("|")) + 2)
        # check entry row
        self.assertEqual(len(headlines), len(info[2].split()))
        # check aggregated row, which is missing value in "type"-column
        self.assertEqual(len(headlines) - 1, len(info[-2].split()))
        # table ascii separators
        self.assertEqual(info[1], info[-3])

    @mock.patch("locust.stats.time")
    def test_history_rates_at_end_of_run(self, clock):
        clock.time.return_value = 100
        stats = self.runner.stats
        stats.reset_all()
        stats.log_request("GET", "/", 10, 0)
        stats.log_error("GET", "/", "failed")
        clock.time.return_value = 104
        stats.log_request("GET", "/", 10, 0)

        # Generating the HTML report later must not age the rates at its end timestamp.
        clock.time.return_value = 120
        end = locust.stats.format_utc_timestamp(stats.last_request_timestamp)
        locust.stats.update_stats_history(self.runner, end)
        locust.stats.update_stats_history(self.runner)
        for field in ("current_rps", "current_fail_per_sec"):
            self.assertEqual(stats.history[0][field], [end, 0.5])
            self.assertEqual(stats.history[1][field][1], 0)

    def test_print_error_report(self):
        locust.stats.print_error_report(self.stats)
        info = self.mocked_log.info
        self.assertEqual(7, len(info))
        self.assertEqual("Error report", info[0])

        headlines = info[1].replace("# ", "#").split()
        # check number of columns in headlines vs table ascii separator
        self.assertEqual(len(headlines), len(info[2].split("|")))
        # table ascii separators
        self.assertEqual(info[2], info[-2])

    def test_print_stats_json_keeps_stats(self):
        with mock.patch("sys.stdout", new=StringIO()) as stdout:
            locust.stats.print_stats_json(self.stats)
        printed = {entry["name"]: entry for entry in json.loads(stdout.getvalue())}
        self.assertEqual(2, len(printed))
        self.assertEqual(100, printed["test_entry"]["num_requests"])
        self.assertEqual(20, printed["test_entry"]["num_failures"])

        # the summary table and the csv files are written after the json, so the stats must still be there
        entry = self.stats.get("test_entry", "GET")
        self.assertEqual(100, entry.num_requests)
        self.assertEqual(20, entry.num_failures)
        self.assertEqual(99, entry.max_response_time)

    def test_save_stats_json_keeps_stats(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            filename = os.path.join(temp_dir, "stats")
            # --json and --json-file can be used together, so the stats are serialized twice
            with mock.patch("sys.stdout", new=StringIO()):
                locust.stats.print_stats_json(self.stats)
            locust.stats.save_stats_json(self.stats, filename)
            with open(f"{filename}.json", encoding="utf-8") as f:
                saved = {entry["name"]: entry for entry in json.load(f)}
        self.assertEqual(2, len(saved))
        self.assertEqual(100, saved["test_entry"]["num_requests"])
        self.assertEqual(100, self.stats.get("test_entry", "GET").num_requests)


class TestCsvStats(LocustTestCase):
    STATS_BASE_NAME = "test"
    STATS_FILENAME = f"{STATS_BASE_NAME}_stats.csv"
    STATS_HISTORY_FILENAME = f"{STATS_BASE_NAME}_stats_history.csv"
    STATS_FAILURES_FILENAME = f"{STATS_BASE_NAME}_failures.csv"
    STATS_EXCEPTIONS_FILENAME = f"{STATS_BASE_NAME}_exceptions.csv"

    def setUp(self):
        super().setUp()
        self.remove_file_if_exists(self.STATS_FILENAME)
        self.remove_file_if_exists(self.STATS_HISTORY_FILENAME)
        self.remove_file_if_exists(self.STATS_FAILURES_FILENAME)
        self.remove_file_if_exists(self.STATS_EXCEPTIONS_FILENAME)

    def tearDown(self):
        self.remove_file_if_exists(self.STATS_FILENAME)
        self.remove_file_if_exists(self.STATS_HISTORY_FILENAME)
        self.remove_file_if_exists(self.STATS_FAILURES_FILENAME)
        self.remove_file_if_exists(self.STATS_EXCEPTIONS_FILENAME)

    def remove_file_if_exists(self, filename):
        if os.path.exists(filename):
            os.remove(filename)

    def test_write_csv_files(self):
        _write_csv_files(self.environment, self.STATS_BASE_NAME)
        self.assertTrue(os.path.exists(self.STATS_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_HISTORY_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_FAILURES_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_EXCEPTIONS_FILENAME))

    def test_write_csv_files_full_history(self):
        _write_csv_files(self.environment, self.STATS_BASE_NAME, full_history=True)
        self.assertTrue(os.path.exists(self.STATS_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_HISTORY_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_FAILURES_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_EXCEPTIONS_FILENAME))

    @mock.patch("locust.stats.CSV_STATS_INTERVAL_SEC", new=_TEST_CSV_STATS_INTERVAL_SEC)
    def test_csv_stats_writer(self):
        _write_csv_files(self.environment, self.STATS_BASE_NAME)

        self.assertTrue(os.path.exists(self.STATS_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_HISTORY_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_FAILURES_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_EXCEPTIONS_FILENAME))

        with open(self.STATS_HISTORY_FILENAME) as f:
            reader = csv.DictReader(f)
            rows = [r for r in reader]

        self.assertEqual(2, len(rows))
        self.assertEqual("Aggregated", rows[0]["Name"])
        self.assertEqual("Aggregated", rows[1]["Name"])

    @mock.patch("locust.stats.CSV_STATS_INTERVAL_SEC", new=_TEST_CSV_STATS_INTERVAL_SEC)
    def test_csv_stats_writer_writes_final_stats_on_close(self):
        stats_writer = StatsCSVFileWriter(self.environment, PERCENTILES_TO_REPORT, self.STATS_BASE_NAME)
        greenlet = gevent.spawn(stats_writer)
        gevent.sleep(_TEST_CSV_STATS_INTERVAL_WAIT_SEC)
        gevent.kill(greenlet)
        self.runner.stats.log_request("GET", "/", 100, content_length=666)
        stats_writer.close_files()

        with open(self.STATS_FILENAME) as f:
            rows = list(csv.DictReader(f))
        self.assertEqual("1", rows[-1]["Request Count"])

    @mock.patch("locust.stats.CSV_STATS_INTERVAL_SEC", new=_TEST_CSV_STATS_INTERVAL_SEC)
    def test_csv_stats_writer_final_stats_after_json_output(self):
        stats_writer = StatsCSVFileWriter(self.environment, PERCENTILES_TO_REPORT, self.STATS_BASE_NAME)
        greenlet = gevent.spawn(stats_writer)
        gevent.sleep(_TEST_CSV_STATS_INTERVAL_WAIT_SEC)
        gevent.kill(greenlet)
        self.runner.stats.log_request("GET", "/", 100, content_length=666)
        # on shutdown the json stats (--json / --json-file) are written before the csv files are closed
        with mock.patch("sys.stdout", new=StringIO()):
            locust.stats.print_stats_json(self.runner.stats)
        stats_writer.close_files()

        with open(self.STATS_FILENAME) as f:
            rows = list(csv.DictReader(f))
        self.assertEqual("/", rows[0]["Name"])
        self.assertEqual("1", rows[0]["Request Count"])

    @mock.patch("locust.stats.CSV_STATS_INTERVAL_SEC", new=_TEST_CSV_STATS_INTERVAL_SEC)
    def test_csv_stats_writer_full_history(self):
        stats_writer = StatsCSVFileWriter(
            self.environment, PERCENTILES_TO_REPORT, self.STATS_BASE_NAME, full_history=True
        )

        for i in range(10):
            self.runner.stats.log_request("GET", "/", 100, content_length=666)

        greenlet = gevent.spawn(stats_writer)
        gevent.sleep(10)

        for i in range(10):
            self.runner.stats.log_request("GET", "/", 10, content_length=666)

        gevent.sleep(5)

        gevent.sleep(_TEST_CSV_STATS_INTERVAL_WAIT_SEC)
        gevent.kill(greenlet)
        stats_writer.close_files()

        self.assertTrue(os.path.exists(self.STATS_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_HISTORY_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_FAILURES_FILENAME))
        self.assertTrue(os.path.exists(self.STATS_EXCEPTIONS_FILENAME))

        with open(self.STATS_HISTORY_FILENAME) as f:
            reader = csv.DictReader(f)
            rows = [r for r in reader]

        self.assertGreaterEqual(len(rows), 130)

        self.assertEqual("/", rows[0]["Name"])
        self.assertEqual("Aggregated", rows[1]["Name"])
        self.assertEqual("/", rows[2]["Name"])
        self.assertEqual("Aggregated", rows[3]["Name"])
        self.assertEqual("20", rows[-1]["Total Request Count"])

        saw100 = False
        saw10 = False

        for row in rows:
            if not saw100 and row["95%"] == "100":
                saw100 = True
            elif saw100 and row["95%"] == "10":
                saw10 = True
                break

        self.assertTrue(saw100, "Never saw 95th percentile increase to 100")
        self.assertTrue(saw10, "Never saw 95th percentile decrease to 10")

    def test_stats_history_without_response_times_cache(self):
        # Worker nodes keep no response times cache, so the history rows fall back to the total percentiles
        environment = Environment()
        environment.stats = RequestStats(use_response_times_cache=False)
        stats_writer = StatsCSVFileWriter(environment, PERCENTILES_TO_REPORT, self.STATS_BASE_NAME, full_history=True)
        environment.stats.log_request("GET", "/", 100, content_length=0)

        data = StringIO()
        stats_writer._stats_history_data_rows(csv.writer(data), time.time())
        stats_writer.close_files()
        rows = list(csv.DictReader(StringIO(data.getvalue()), fieldnames=stats_writer.stats_history_csv_columns))

        self.assertEqual(["/", "Aggregated"], [row["Name"] for row in rows])
        self.assertEqual(["100", "100"], [row["95%"] for row in rows])

    @mock.patch("locust.stats.time")
    def test_csv_history_rates_use_sample_time(self, clock):
        clock.time.return_value = 100
        self.runner.stats.reset_all()
        self.runner.stats.log_request("GET", "/", 10, 0)
        self.runner.stats.log_error("GET", "/", "failed")
        stats_writer = StatsCSVFileWriter(
            self.environment, PERCENTILES_TO_REPORT, self.STATS_BASE_NAME, full_history=True
        )

        # The clock has ticked over while writing the last sample containing the request.
        clock.time.return_value = 113
        data = StringIO()
        stats_writer._stats_history_data_rows(csv.writer(data), 112)
        stats_writer._stats_history_data_rows(csv.writer(data), 113)
        stats_writer.close_files()
        data.seek(0)
        rows = list(csv.DictReader(data, fieldnames=stats_writer.stats_history_csv_columns))
        self.assertEqual([row["Name"] for row in rows], ["/", "Aggregated", "/", "Aggregated"])
        for column in ("Requests/s", "Failures/s"):
            self.assertEqual([float(row[column]) for row in rows], [0.1, 0.1, 0, 0])

    def test_csv_stats_on_master_from_aggregated_stats(self):
        # Failing test for: https://github.com/locustio/locust/issues/1315
        with mock.patch("locust.rpc.rpc.Server", mocked_rpc()) as server:
            environment = Environment()
            stats_writer = StatsCSVFileWriter(
                environment, PERCENTILES_TO_REPORT, self.STATS_BASE_NAME, full_history=True
            )
            master = environment.create_master_runner(master_bind_host="*", master_bind_port=0)
            greenlet = gevent.spawn(stats_writer)
            gevent.sleep(_TEST_CSV_STATS_INTERVAL_WAIT_SEC)

            server.mocked_send(Message("client_ready", __version__, "fake_client"))

            master.stats.entries[("/", "GET")].log(100, 23455)
            master.stats.entries[("/", "GET")].log(800, 23455)
            master.stats.entries[("/", "GET")].log(700, 23455)

            data = {"user_count": 1}
            environment.events.report_to_master.fire(client_id="fake_client", data=data)
            master.stats.clear_all()

            server.mocked_send(Message("stats", data, "fake_client"))
            s = master.stats.entries[("/", "GET")]
            self.assertEqual(700, s.median_response_time)

            gevent.kill(greenlet)
            stats_writer.close_files()

            self.assertTrue(os.path.exists(self.STATS_FILENAME))
            self.assertTrue(os.path.exists(self.STATS_HISTORY_FILENAME))
            self.assertTrue(os.path.exists(self.STATS_FAILURES_FILENAME))
            self.assertTrue(os.path.exists(self.STATS_EXCEPTIONS_FILENAME))

    @mock.patch("locust.stats.CSV_STATS_INTERVAL_SEC", new=_TEST_CSV_STATS_INTERVAL_SEC)
    def test_user_count_in_csv_history_stats(self):
        start_time = int(time.time())

        class TestUser(User):
            wait_time = constant(10)

            @task
            def t(self):
                self.environment.runner.stats.log_request("GET", "/", 10, 10)

        environment = Environment(user_classes=[TestUser])
        stats_writer = StatsCSVFileWriter(environment, PERCENTILES_TO_REPORT, self.STATS_BASE_NAME, full_history=True)
        runner = environment.create_local_runner()
        # spawn a user every _TEST_CSV_STATS_INTERVAL_SEC second
        user_count = 15
        spawn_rate = 5
        assert 1 / 5 == _TEST_CSV_STATS_INTERVAL_SEC
        runner_greenlet = gevent.spawn(runner.start, user_count, spawn_rate)
        gevent.sleep(0.1)

        greenlet = gevent.spawn(stats_writer)
        gevent.sleep(user_count / spawn_rate)
        gevent.kill(greenlet)
        stats_writer.close_files()
        runner.stop()
        gevent.kill(runner_greenlet)

        with open(self.STATS_HISTORY_FILENAME) as f:
            reader = csv.DictReader(f)
            rows = [r for r in reader]

        self.assertEqual(2 * user_count, len(rows))
        for i in range(int(user_count / spawn_rate)):
            for _ in range(spawn_rate):
                row = rows.pop(0)
                self.assertEqual("%i" % ((i + 1) * spawn_rate), row["User Count"])
                self.assertEqual("/", row["Name"])
                self.assertEqual("%i" % ((i + 1) * spawn_rate), row["Total Request Count"])
                self.assertGreaterEqual(int(row["Timestamp"]), start_time)
                row = rows.pop(0)
                self.assertEqual("%i" % ((i + 1) * spawn_rate), row["User Count"])
                self.assertEqual("Aggregated", row["Name"])
                self.assertEqual("%i" % ((i + 1) * spawn_rate), row["Total Request Count"])
                self.assertGreaterEqual(int(row["Timestamp"]), start_time)

    def test_requests_csv_quote_escaping(self):
        with mock.patch("locust.rpc.rpc.Server", mocked_rpc()) as server:
            environment = Environment()
            master = environment.create_master_runner(master_bind_host="*", master_bind_port=0)
            server.mocked_send(Message("client_ready", __version__, "fake_client"))

            request_name_dict = {
                "scenario": "get cashes",
                "path": "/cash/[amount]",
                "arguments": [{"size": 1}],
            }
            request_name_str = json.dumps(request_name_dict)

            master.stats.entries[(request_name_str, "GET")].log(100, 23455)
            data = {"user_count": 1}
            environment.events.report_to_master.fire(client_id="fake_client", data=data)
            master.stats.clear_all()
            server.mocked_send(Message("stats", data, "fake_client"))

            _write_csv_files(environment, self.STATS_BASE_NAME, full_history=True)
            with open(self.STATS_FILENAME) as f:
                reader = csv.DictReader(f)
                rows = [r for r in reader]
                csv_request_name = rows[0].get("Name")
                self.assertEqual(request_name_str, csv_request_name)

    def test_csv_files_are_utf8_with_crlf_line_endings(self):
        name = "/\u0645\u0631\u062d\u0628\u0627/\u4f60\u597d"  # can not be encoded with cp1252
        self.environment.events.request.fire(
            request_type="GET", name=name, response_time=1, response_length=1, exception=None, context={}
        )
        self.environment.events.request.fire(
            request_type="GET", name=name, response_time=1, response_length=1, exception=Exception(name), context={}
        )
        _write_csv_files(self.environment, self.STATS_BASE_NAME, full_history=True)

        for filename in (self.STATS_FILENAME, self.STATS_HISTORY_FILENAME, self.STATS_FAILURES_FILENAME):
            with open(filename, "rb") as f:
                content = f.read()
            self.assertIn(b"\r\n", content)
            self.assertNotIn(b"\r\r\n", content)
            self.assertIn(name, content.decode("utf-8"))

    def test_stats_history(self):
        env1 = Environment(events=locust.events, catch_exceptions=False)
        runner1 = env1.create_master_runner("127.0.0.1", 5558)
        runner1.state = "running"
        env2 = Environment(events=locust.events, catch_exceptions=False)
        runner2 = env2.create_worker_runner("127.0.0.1", 5558)
        greenlet1 = gevent.spawn(stats_history, runner1)
        greenlet2 = gevent.spawn(stats_history, runner2)
        gevent.sleep(0.1)
        hs1 = runner1.stats.history
        hs2 = runner2.stats.history
        gevent.kill(greenlet1)
        gevent.kill(greenlet2)
        self.assertEqual(1, len(hs1))
        self.assertEqual(0, len(hs2))


class TestStatsEntryResponseTimesCache(unittest.TestCase):
    def setUp(self, *args, **kwargs):
        super().setUp(*args, **kwargs)
        self.stats = RequestStats()

    def test_response_times_cached(self):
        s = StatsEntry(self.stats, "/", "GET", use_response_times_cache=True)
        self.assertEqual(1, len(s.response_times_cache))
        s.log(11, 1337)
        self.assertEqual(1, len(s.response_times_cache))
        s.last_request_timestamp -= 1
        s.log(666, 1337)
        self.assertEqual(2, len(s.response_times_cache))
        self.assertEqual(
            CachedResponseTimes(
                response_times={11: 1},
                num_requests=1,
                num_none_requests=0,
            ),
            s.response_times_cache[int(s.last_request_timestamp) - 1],
        )

    def test_response_times_not_cached_if_not_enabled(self):
        s = StatsEntry(self.stats, "/", "GET")
        s.log(11, 1337)
        self.assertEqual(None, s.response_times_cache)
        s.last_request_timestamp -= 1
        s.log(666, 1337)
        self.assertEqual(None, s.response_times_cache)

    def test_latest_total_response_times_pruned(self):
        """
        Check that RequestStats.latest_total_response_times are pruned when exceeding 20 entries
        """
        s = StatsEntry(self.stats, "/", "GET", use_response_times_cache=True)
        t = int(time.time())
        for i in reversed(range(2, 30)):
            s.response_times_cache[t - i] = CachedResponseTimes(response_times={}, num_requests=0, num_none_requests=0)
        self.assertEqual(29, len(s.response_times_cache))
        s.log(17, 1337)
        s.last_request_timestamp -= 1
        s.log(1, 1)
        self.assertEqual(20, len(s.response_times_cache))
        self.assertEqual(
            CachedResponseTimes(response_times={17: 1}, num_requests=1, num_none_requests=0),
            s.response_times_cache.popitem(last=True)[1],
        )

    def test_get_current_response_time_percentile(self):
        s = StatsEntry(self.stats, "/", "GET", use_response_times_cache=True)
        t = int(time.time())
        s.response_times_cache[t - 10] = CachedResponseTimes(
            response_times={i: 1 for i in range(100)}, num_requests=200, num_none_requests=0
        )
        s.response_times_cache[t - 10].response_times[1] = 201

        s.response_times = {i: 2 for i in range(100)}
        s.response_times[1] = 202
        s.num_requests = 300
        # as log() would have set them for these response times
        s.min_response_time, s.max_response_time = 0, 99

        self.assertEqual(95, s.get_current_response_time_percentile(0.95))

    def test_get_current_response_time_percentile_with_none_response_times(self):
        s = StatsEntry(self.stats, "/", "GET", use_response_times_cache=True)
        t = int(time.time())
        s.response_times_cache[t - 10] = CachedResponseTimes(
            response_times={i: 1 for i in range(100)}, num_requests=200, num_none_requests=100
        )

        s.response_times = {i: 2 for i in range(100)}
        s.num_requests = 400
        s.num_none_requests = 200
        # as log() would have set them for these response times
        s.min_response_time, s.max_response_time = 0, 99

        self.assertEqual(95, s.get_current_response_time_percentile(0.95))

    def test_get_current_response_time_percentile_within_min_max_bounds(self):
        s = StatsEntry(self.stats, "/", "GET", use_response_times_cache=True)
        t = int(time.time())
        s.response_times_cache[t - 10] = CachedResponseTimes(response_times={}, num_requests=0, num_none_requests=0)
        for _ in range(99):
            s.log(1020, 0)  # rounded 1000, which is below the min
        s.log(1460, 0)  # rounded 1500, which is above the max

        self.assertEqual(s.get_current_response_time_percentile(0.5), 1020)
        self.assertEqual(s.get_current_response_time_percentile(0.95), 1020)
        self.assertEqual(s.get_current_response_time_percentile(1.0), 1460)

    def test_get_current_response_time_percentile_without_requests_in_window(self):
        s = StatsEntry(self.stats, "/", "GET", use_response_times_cache=True)
        s.log(1020, 0)
        t = int(time.time())
        # every request is older than the window, so there is nothing to bound
        s.response_times_cache[t - 10] = CachedResponseTimes(
            response_times=dict(s.response_times), num_requests=s.num_requests, num_none_requests=0
        )

        self.assertEqual(s.get_current_response_time_percentile(0.95), 0)

    def test_get_current_response_time_percentile_outside_cache_window(self):
        s = StatsEntry(self.stats, "/", "GET", use_response_times_cache=True)
        # an empty response times cache, current time will not be in this cache
        s.response_times_cache = {}
        self.assertEqual(None, s.get_current_response_time_percentile(0.95))

    def test_diff_response_times_dicts(self):
        self.assertEqual(
            {1: 5, 6: 8},
            diff_response_time_dicts(
                {1: 6, 6: 16, 2: 2},
                {1: 1, 6: 8, 2: 2},
            ),
        )
        self.assertEqual(
            {},
            diff_response_time_dicts(
                {},
                {},
            ),
        )
        self.assertEqual(
            {10: 15},
            diff_response_time_dicts(
                {10: 15},
                {},
            ),
        )
        self.assertEqual(
            {10: 10},
            diff_response_time_dicts(
                {10: 10},
                {},
            ),
        )
        self.assertEqual(
            {},
            diff_response_time_dicts(
                {1: 1},
                {1: 1},
            ),
        )


class TestStatsEntry(unittest.TestCase):
    def parse_string_output(self, text):
        tokenlist = re.split(r"[\s\(\)%|]+", text.strip())
        tokens = {
            "method": tokenlist[0],
            "name": tokenlist[1],
            "request_count": int(tokenlist[2]),
            "failure_count": int(tokenlist[3]),
            "failure_percentage": float(tokenlist[4]),
        }
        return tokens

    def setUp(self, *args, **kwargs):
        super().setUp(*args, **kwargs)
        self.stats = RequestStats()

    def test_fail_ratio_with_no_failures(self):
        REQUEST_COUNT = 10
        FAILURE_COUNT = 0
        EXPECTED_FAIL_RATIO = 0.0

        s = StatsEntry(self.stats, "/", "GET")
        s.num_requests = REQUEST_COUNT
        s.num_failures = FAILURE_COUNT

        self.assertAlmostEqual(s.fail_ratio, EXPECTED_FAIL_RATIO)
        output_fields = self.parse_string_output(str(s))
        self.assertEqual(output_fields["request_count"], REQUEST_COUNT)
        self.assertEqual(output_fields["failure_count"], FAILURE_COUNT)
        self.assertAlmostEqual(output_fields["failure_percentage"], EXPECTED_FAIL_RATIO * 100)

    def test_fail_ratio_with_all_failures(self):
        REQUEST_COUNT = 10
        FAILURE_COUNT = 10
        EXPECTED_FAIL_RATIO = 1.0

        s = StatsEntry(self.stats, "/", "GET")
        s.num_requests = REQUEST_COUNT
        s.num_failures = FAILURE_COUNT

        self.assertAlmostEqual(s.fail_ratio, EXPECTED_FAIL_RATIO)
        output_fields = self.parse_string_output(str(s))
        self.assertEqual(output_fields["request_count"], REQUEST_COUNT)
        self.assertEqual(output_fields["failure_count"], FAILURE_COUNT)
        self.assertAlmostEqual(output_fields["failure_percentage"], EXPECTED_FAIL_RATIO * 100)

    def test_fail_ratio_with_half_failures(self):
        REQUEST_COUNT = 10
        FAILURE_COUNT = 5
        EXPECTED_FAIL_RATIO = 0.5

        s = StatsEntry(self.stats, "/", "GET")
        s.num_requests = REQUEST_COUNT
        s.num_failures = FAILURE_COUNT

        self.assertAlmostEqual(s.fail_ratio, EXPECTED_FAIL_RATIO)
        output_fields = self.parse_string_output(str(s))
        self.assertEqual(output_fields["request_count"], REQUEST_COUNT)
        self.assertEqual(output_fields["failure_count"], FAILURE_COUNT)
        self.assertAlmostEqual(output_fields["failure_percentage"], EXPECTED_FAIL_RATIO * 100)


class TestRequestStatsWithWebserver(WebserverTestCase):
    def setUp(self):
        super().setUp()

        class MyUser(HttpUser):
            host = "http://127.0.0.1:%i" % self.port

        self.locust = MyUser(self.environment)

    def test_request_stats_content_length(self):
        self.locust.client.get("/ultra_fast")
        self.assertEqual(
            self.runner.stats.entries[("/ultra_fast", "GET")].avg_content_length, len("This is an ultra fast response")
        )
        self.locust.client.get("/ultra_fast")
        # test legacy stats.get() function sometimes too
        self.assertEqual(
            self.runner.stats.get("/ultra_fast", "GET").avg_content_length, len("This is an ultra fast response")
        )

    def test_request_stats_no_content_length(self):
        path = "/no_content_length"
        self.locust.client.get(path)
        self.assertEqual(
            self.runner.stats.entries[(path, "GET")].avg_content_length,
            len("This response does not have content-length in the header"),
        )

    def test_request_stats_no_content_length_streaming(self):
        path = "/no_content_length"
        self.locust.client.get(path, stream=True)
        self.assertEqual(0, self.runner.stats.entries[(path, "GET")].avg_content_length)

    def test_request_stats_named_endpoint(self):
        self.locust.client.get("/ultra_fast", name="my_custom_name")
        self.assertEqual(1, self.runner.stats.entries[("my_custom_name", "GET")].num_requests)

    def test_request_stats_named_endpoint_request_name(self):
        self.locust.client.request_name = "my_custom_name_1"
        self.locust.client.get("/ultra_fast")
        self.assertEqual(1, self.runner.stats.entries[("my_custom_name_1", "GET")].num_requests)
        self.locust.client.request_name = None

    def test_request_stats_named_endpoint_rename_request(self):
        with self.locust.client.rename_request("my_custom_name_3"):
            self.locust.client.get("/ultra_fast")
        self.assertEqual(1, self.runner.stats.entries[("my_custom_name_3", "GET")].num_requests)

    def test_request_stats_query_variables(self):
        self.locust.client.get("/ultra_fast?query=1")
        self.assertEqual(1, self.runner.stats.entries[("/ultra_fast?query=1", "GET")].num_requests)

    def test_request_stats_put(self):
        self.locust.client.put("/put")
        self.assertEqual(1, self.runner.stats.entries[("/put", "PUT")].num_requests)

    def test_request_connection_error(self):
        class MyUser(HttpUser):
            host = "http://localhost:1"

        locust = MyUser(self.environment)
        response = locust.client.get("/", timeout=0.1)
        self.assertEqual(response.status_code, 0)
        self.assertEqual(1, self.runner.stats.entries[("/", "GET")].num_failures)
        self.assertEqual(1, self.runner.stats.entries[("/", "GET")].num_requests)


class MyTaskSet(TaskSet):
    @task(75)
    def root_task(self):
        pass

    @task(25)
    class MySubTaskSet(TaskSet):
        @task
        def task1(self):
            pass

        @task
        def task2(self):
            pass


class TestInspectUser(unittest.TestCase):
    def test_get_task_ratio_relative(self):
        ratio = _get_task_ratio([MyTaskSet], False, 1.0)
        self.assertEqual(1.0, ratio["MyTaskSet"]["ratio"])
        self.assertEqual(0.75, ratio["MyTaskSet"]["tasks"]["root_task"]["ratio"])
        self.assertEqual(0.25, ratio["MyTaskSet"]["tasks"]["MySubTaskSet"]["ratio"])
        self.assertEqual(0.5, ratio["MyTaskSet"]["tasks"]["MySubTaskSet"]["tasks"]["task1"]["ratio"])
        self.assertEqual(0.5, ratio["MyTaskSet"]["tasks"]["MySubTaskSet"]["tasks"]["task2"]["ratio"])

    def test_get_task_ratio_total(self):
        ratio = _get_task_ratio([MyTaskSet], True, 1.0)
        self.assertEqual(1.0, ratio["MyTaskSet"]["ratio"])
        self.assertEqual(0.75, ratio["MyTaskSet"]["tasks"]["root_task"]["ratio"])
        self.assertEqual(0.25, ratio["MyTaskSet"]["tasks"]["MySubTaskSet"]["ratio"])
        self.assertEqual(0.125, ratio["MyTaskSet"]["tasks"]["MySubTaskSet"]["tasks"]["task1"]["ratio"])
        self.assertEqual(0.125, ratio["MyTaskSet"]["tasks"]["MySubTaskSet"]["tasks"]["task2"]["ratio"])


class TestBucketResponseTime(unittest.TestCase):
    def test_default_bucketing(self):
        cases = [
            # (input, expected)
            (0, 0),
            (45, 45),
            (99, 99),
            (1.4, 1),
            (1.5, 2),
            (99.9, 100),
            (100, 100),
            (147, 150),
            (999, 1000),
            (1000, 1000),
            (3432, 3400),
            (9999, 10000),
            (10000, 10000),
            (58760, 59000),
        ]
        for response_time, expected in cases:
            self.assertEqual(bucket_response_time(response_time), expected, f"response_time={response_time}")

    def test_custom_bucket_function_override(self):
        original = locust.stats.bucket_response_time
        try:
            # Replace with a function that returns response times as-is (no rounding)
            locust.stats.bucket_response_time = lambda rt: int(rt)

            stats = RequestStats()
            s = StatsEntry(stats, "custom_bucket_test", "GET")
            s.log(147, 0)
            s.log(3432, 0)

            # With the identity function, keys should be the exact values
            self.assertIn(147, s.response_times)
            self.assertIn(3432, s.response_times)
            # The default would have rounded 147 -> 150, so 150 should NOT be present
            self.assertNotIn(150, s.response_times)
        finally:
            locust.stats.bucket_response_time = original
