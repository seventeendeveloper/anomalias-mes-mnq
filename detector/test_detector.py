#!/usr/bin/env python3
"""Pruebas del detector con datos sinteticos (sin red).

Ejecutar:  python -m unittest discover -s detector -v
"""

from __future__ import annotations

import contextlib
import csv
import datetime as dt
import io
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import anomaly_detector as ad  # noqa: E402


def make_series(returns: list[float], start_epoch: int = 1_700_000_000, step: int = 300, start_price: float = 100.0):
    """Construye cierres e epochs a partir de una lista de retornos logaritmicos."""
    epochs = [start_epoch + i * step for i in range(len(returns) + 1)]
    closes = {epochs[0]: start_price}
    price = start_price
    for i, r in enumerate(returns, start=1):
        price = price * math.exp(r)
        closes[epochs[i]] = price
    return epochs, closes


def bars_from_closes(closes: dict[int, float]) -> dict[int, dict]:
    """Convierte cierres en velas sin rango (maximo = minimo = cierre)."""
    return {epoch: {"close": close, "high": close, "low": close} for epoch, close in closes.items()}


def masked_series(shock: float = 0.0045):
    """Retornos con un pico previo dentro de la ventana que infla la desviacion tipica.

    La Z clasica del ultimo retorno queda por debajo de 3, pero la Z robusta es
    alta. Devuelve (epochs, sp_closes, nq_closes, rangos).
    """
    base = [0.0002 if i % 2 == 0 else -0.0002 for i in range(25)]
    small = [0.0002 if i % 2 == 0 else -0.0002 for i in range(15)]
    returns = base + [0.01] + small + [shock]
    epochs, sp_closes = make_series(returns, start_price=5000.0)
    _, nq_closes = make_series(returns, start_price=20000.0)
    ranges = {epoch: 1.0 for epoch in epochs}
    ranges[epochs[-1]] = 3.0
    return epochs, sp_closes, nq_closes, ranges


class TimeTests(unittest.TestCase):
    def test_eastern_winter_is_utc_minus_5(self):
        epoch = int(dt.datetime(2026, 12, 22, 14, 30, tzinfo=dt.timezone.utc).timestamp())
        self.assertEqual(ad._et_iso(epoch), "2026-12-22 09:30")
        self.assertEqual(ad._utc_iso(epoch), "2026-12-22T14:30:00Z")

    def test_eastern_summer_is_utc_minus_4(self):
        # 2026-07-15 14:30 UTC -> 10:30 EDT
        epoch = int(dt.datetime(2026, 7, 15, 14, 30, tzinfo=dt.timezone.utc).timestamp())
        self.assertEqual(ad._et_iso(epoch), "2026-07-15 10:30")

    def test_to_eastern_has_correct_utc_offset(self):
        winter = int(dt.datetime(2026, 12, 22, 14, 30, tzinfo=dt.timezone.utc).timestamp())
        summer = int(dt.datetime(2026, 7, 15, 14, 30, tzinfo=dt.timezone.utc).timestamp())
        self.assertEqual(ad.to_eastern(winter).utcoffset(), dt.timedelta(hours=-5))
        self.assertEqual(ad.to_eastern(summer).utcoffset(), dt.timedelta(hours=-4))

    def test_dst_boundaries(self):
        # 2026: DST starts Sunday March 8 2026 07:00 UTC, ends Sunday November 1 2026 06:00 UTC
        before = dt.datetime(2026, 3, 8, 6, 59, tzinfo=dt.timezone.utc)
        after = dt.datetime(2026, 3, 8, 7, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(ad.eastern_offset_hours(before), -5)
        self.assertEqual(ad.eastern_offset_hours(after), -4)
        before_end = dt.datetime(2026, 11, 1, 5, 59, tzinfo=dt.timezone.utc)
        after_end = dt.datetime(2026, 11, 1, 6, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(ad.eastern_offset_hours(before_end), -4)
        self.assertEqual(ad.eastern_offset_hours(after_end), -5)


class DefaultsTests(unittest.TestCase):
    def test_default_symbols_are_futures_mes_mnq(self):
        self.assertEqual(ad.DEFAULT_SYMBOLS["SP"], "MES=F")
        self.assertEqual(ad.DEFAULT_SYMBOLS["NQ"], "MNQ=F")
        self.assertEqual(ad.DEFAULT_SESSION, "rth")

    def test_parse_args_defaults(self):
        args = ad.parse_args([])
        self.assertEqual(args.sp, "MES=F")
        self.assertEqual(args.nq, "MNQ=F")
        self.assertEqual(args.session, "rth")


class SessionTests(unittest.TestCase):
    def test_rth_keeps_only_regular_session_weekdays(self):
        def epoch(y, m, d, hh, mm):
            return int(dt.datetime(y, m, d, hh, mm, tzinfo=dt.timezone.utc).timestamp())
        # 2026-12-22 (martes, invierno ET = UTC-5).
        closes = {
            epoch(2026, 12, 22, 13, 25): 1.0,  # 08:25 ET fuera
            epoch(2026, 12, 22, 14, 30): 2.0,  # 09:30 ET dentro
            epoch(2026, 12, 22, 20, 55): 3.0,  # 15:55 ET dentro
            epoch(2026, 12, 22, 21, 0): 4.0,   # 16:00 ET fuera
        }
        kept, dropped = ad.filter_session(closes, "rth")
        self.assertEqual(sorted(kept), [epoch(2026, 12, 22, 14, 30), epoch(2026, 12, 22, 20, 55)])
        self.assertEqual(dropped, 2)

    def test_rth_drops_weekend(self):
        saturday = int(dt.datetime(2026, 12, 26, 15, 0, tzinfo=dt.timezone.utc).timestamp())
        kept, dropped = ad.filter_session({saturday: 1.0}, "rth")
        self.assertEqual(kept, {})
        self.assertEqual(dropped, 1)

    def test_all_session_keeps_everything(self):
        closes = {1: 1.0, 2: 2.0}
        kept, dropped = ad.filter_session(closes, "all")
        self.assertEqual(kept, closes)
        self.assertEqual(dropped, 0)

    def test_invalid_session_raises(self):
        with self.assertRaises(ad.DetectorError):
            ad.filter_session({}, "overnight")


class IntervalTests(unittest.TestCase):
    def test_interval_to_seconds(self):
        self.assertEqual(ad.interval_to_seconds("5m"), 300)
        self.assertEqual(ad.interval_to_seconds("15m"), 900)
        self.assertEqual(ad.interval_to_seconds("1h"), 3600)
        self.assertEqual(ad.interval_to_seconds("1d"), 86400)

    def test_interval_invalid_raises(self):
        for bad in ("", "5", "5x", "0m", "-5m", None):
            with self.assertRaises(ad.DetectorError):
                ad.interval_to_seconds(bad)  # type: ignore[arg-type]


class IncompleteBarTests(unittest.TestCase):
    def test_drops_only_bars_not_closed_yet(self):
        # Velas de 5m: 14:30, 14:35, 14:40. A las 14:42 solo 14:30 y 14:35 cerraron.
        base = int(dt.datetime(2026, 12, 22, 14, 30, tzinfo=dt.timezone.utc).timestamp())
        closes = {base: 100.0, base + 300: 101.0, base + 600: 102.0}
        now = base + 720  # 14:42 UTC -> la vela de 14:40 sigue abierta
        kept, dropped = ad.filter_complete_bars(closes, 300, now)
        self.assertEqual(list(kept), [base, base + 300])
        self.assertEqual(dropped, 1)
        self.assertNotIn(base + 600, kept)

    def test_bar_closing_exactly_now_is_complete(self):
        base = int(dt.datetime(2026, 12, 22, 14, 30, tzinfo=dt.timezone.utc).timestamp())
        closes = {base: 100.0, base + 300: 101.0}
        kept, dropped = ad.filter_complete_bars(closes, 300, base + 600)
        self.assertEqual(len(kept), 2)
        self.assertEqual(dropped, 0)

    def test_zero_bar_seconds_raises(self):
        with self.assertRaises(ad.DetectorError):
            ad.filter_complete_bars({0: 1.0}, 0, 100)


class MathTests(unittest.TestCase):
    def test_log_returns(self):
        closes = {0: 100.0, 300: 110.0, 600: 99.0}
        returns = ad.log_returns([0, 300, 600], closes)
        self.assertIsNone(returns[0])
        self.assertAlmostEqual(returns[1], math.log(1.1), places=12)
        self.assertAlmostEqual(returns[2], math.log(0.9), places=12)

    def test_log_return_missing_price_is_none(self):
        closes = {0: 100.0, 300: 110.0, 600: 99.0}
        returns = ad.log_returns([0, 300, 450, 600], closes)
        self.assertIsNone(returns[2])  # 450 sin cierre
        self.assertIsNone(returns[3])  # la vela anterior (450) no tiene cierre -> None

    def test_log_return_rejects_gap_inside_same_day(self):
        # 2026-12-22 15:00 y 15:10 UTC (mismo dia ET): falta la vela de 15:05.
        base = int(dt.datetime(2026, 12, 22, 15, 0, tzinfo=dt.timezone.utc).timestamp())
        closes = {base: 100.0, base + 600: 101.0, base + 900: 102.0}
        returns = ad.log_returns([base, base + 600, base + 900], closes, 300)
        self.assertIsNone(returns[1])
        self.assertAlmostEqual(returns[2], math.log(102.0 / 101.0), places=12)

    def test_log_return_allows_overnight_session_gap(self):
        # 2026-12-22 20:55 UTC (15:55 ET) y 2026-12-23 14:30 UTC (09:30 ET).
        day1 = int(dt.datetime(2026, 12, 22, 20, 55, tzinfo=dt.timezone.utc).timestamp())
        day2 = int(dt.datetime(2026, 12, 23, 14, 30, tzinfo=dt.timezone.utc).timestamp())
        returns = ad.log_returns([day1, day2], {day1: 100.0, day2: 101.0}, 300)
        self.assertAlmostEqual(returns[1], math.log(1.01), places=12)

    def test_rolling_z_excludes_current_bar(self):
        # 20 retornos base: alternan +0.001 y -0.001; el retorno 21 es +0.01.
        base = [0.001 if i % 2 == 0 else -0.001 for i in range(20)]
        returns = [None] + base + [0.01]
        z = ad.rolling_z(returns, 20)
        self.assertIsNone(z[20])  # la ventana incluiria el retorno None inicial
        self.assertIsNotNone(z[21])
        window = base
        mean = sum(window) / 20
        sd = math.sqrt(sum((x - mean) ** 2 for x in window) / 19)
        self.assertAlmostEqual(z[21], (0.01 - mean) / sd, places=12)
        # Si la ventana incluyera el valor actual, el Z seria menor: comprobarlo.
        with_current = base + [0.01]
        mean2 = sum(with_current) / 21
        sd2 = math.sqrt(sum((x - mean2) ** 2 for x in with_current) / 20)
        self.assertNotAlmostEqual(z[21], (0.01 - mean2) / sd2, places=6)

    def test_rolling_z_needs_full_window(self):
        returns = [None] + [0.001] * 19
        z = ad.rolling_z(returns, 20)
        self.assertTrue(all(v is None for v in z))

    def test_rolling_stats_matches_rolling_z(self):
        base = [0.001 if i % 2 == 0 else -0.001 for i in range(20)]
        returns = [None] + base + [0.01]
        stats = ad.rolling_stats(returns, 20)
        z = ad.rolling_z(returns, 20)
        self.assertIsNone(stats[20])
        mean, sd = stats[21]
        self.assertAlmostEqual(mean, sum(base) / 20, places=12)
        self.assertAlmostEqual(z[21], (0.01 - mean) / sd, places=12)

    def test_build_rows_bands_match_z_and_channel(self):
        base = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)]
        returns = base + [-0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        last = rows[-1]
        # La senal negativa queda por debajo del borde inferior del canal.
        self.assertLess(last["sp_return"], last["sp_lower"])
        self.assertLess(last["nq_return"], last["nq_lower"])
        self.assertLess(last["sp_lower"], last["sp_upper"])
        for key in ("sp_upper", "sp_lower", "nq_upper", "nq_lower"):
            self.assertTrue(math.isfinite(last[key]))

    def test_robust_z_ignores_inflated_window(self):
        # Un pico previo infla la desviacion tipica clasica; la Z robusta no.
        base = [0.0002 if i % 2 == 0 else -0.0002 for i in range(19)]
        returns = [None] + base + [0.01] + [0.0045]
        robust = ad.rolling_robust_z(returns, 20)
        classic = ad.rolling_z(returns, 20)
        self.assertIsNone(robust[20])  # la ventana incluye el None inicial
        self.assertIsNotNone(robust[21])
        self.assertGreater(robust[21], 4.0)
        self.assertLess(abs(classic[21]), 3.0)

    def test_robust_z_excludes_current_bar(self):
        base = [0.0002 if i % 2 == 0 else -0.0002 for i in range(20)]
        returns = [None] + base + [0.01]
        robust = ad.rolling_robust_z(returns, 20)
        # Con la vela actual dentro, el 0.01 quedaria dentro de la escala.
        self.assertGreater(robust[21], 4.0)

    def test_robust_z_zero_mad_is_none(self):
        returns = [None] + [0.0] * 25
        robust = ad.rolling_robust_z(returns, 20)
        self.assertTrue(all(v is None for v in robust))

    def test_rolling_z_zero_variance_is_none(self):
        returns = [None] + [0.0] * 25
        z = ad.rolling_z(returns, 20)
        self.assertTrue(all(v is None for v in z))

    def test_rolling_z_window_too_small_raises(self):
        with self.assertRaises(ad.DetectorError):
            ad.rolling_z([None, 0.1, 0.2], 1)

    def test_anomaly_flag_boundaries(self):
        self.assertEqual(ad.anomaly_flag(3.0, 3.0), 1)       # >= umbral
        self.assertEqual(ad.anomaly_flag(2.9999, 3.0), 0)
        self.assertEqual(ad.anomaly_flag(-3.0, 3.0), -1)
        self.assertEqual(ad.anomaly_flag(-2.9999, 3.0), 0)
        self.assertEqual(ad.anomaly_flag(None, 3.0), 0)

    def test_classify_rules(self):
        self.assertEqual(ad.classify(1, 1), (1, "ANOMALIA POSITIVA SIMULTANEA"))
        self.assertEqual(ad.classify(-1, -1), (-1, "ANOMALIA NEGATIVA SIMULTANEA"))
        self.assertEqual(ad.classify(1, -1), (0, "ANOMALIA DE SIGNOS OPUESTOS"))
        self.assertEqual(ad.classify(-1, 1), (0, "ANOMALIA DE SIGNOS OPUESTOS"))
        self.assertEqual(ad.classify(1, 0), (0, "ANOMALIA SOLO SP"))
        self.assertEqual(ad.classify(0, -1), (0, "ANOMALIA SOLO NQ"))
        self.assertEqual(ad.classify(0, 0), (0, ""))


class BuildRowsTests(unittest.TestCase):
    def setUp(self):
        # 40 retornos base suaves y luego una caida fuerte comun a los dos indices.
        self.base = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)]
        self.shock = -0.02

    def test_simultaneous_negative_signal(self):
        returns = self.base + [self.shock]
        sp_epochs, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)  # mismos retornos
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        # 32 cierres -> 31 retornos utiles; la primera ventana completa sin None
        # termina en el retorno 21, asi que hay 32 - 21 = 11 filas.
        self.assertEqual(len(rows), len(returns) - 20)  # filas con ventana completa
        last = rows[-1]
        self.assertEqual(last["signal"], -1)
        self.assertEqual(last["kind"], "ANOMALIA NEGATIVA SIMULTANEA")
        self.assertLess(last["sp_z"], -3.0)
        self.assertAlmostEqual(last["sp_return"], self.shock, places=12)
        self.assertAlmostEqual(last["nq_return"], self.shock, places=12)
        # El retorno de la vela 0 (None) no entra: primera fila valida en indice 21.
        self.assertEqual(last["epoch"], sp_epochs[-1])

    def test_opposite_signs_is_not_a_signal(self):
        sp_returns = self.base + [self.shock]
        nq_returns = self.base + [-self.shock]  # sube con la misma fuerza
        _, sp_closes = make_series(sp_returns, start_price=5000.0)
        _, nq_closes = make_series(nq_returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        last = rows[-1]
        self.assertEqual(last["signal"], 0)
        self.assertEqual(last["sp_flag"], -1)
        self.assertEqual(last["nq_flag"], 1)
        self.assertEqual(last["kind"], "ANOMALIA DE SIGNOS OPUESTOS")

    def test_one_index_only_is_not_a_signal(self):
        sp_returns = self.base + [self.shock]
        nq_returns = self.base + [0.0001]
        _, sp_closes = make_series(sp_returns, start_price=5000.0)
        _, nq_closes = make_series(nq_returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        last = rows[-1]
        self.assertEqual(last["signal"], 0)
        self.assertEqual(last["sp_flag"], -1)
        self.assertEqual(last["nq_flag"], 0)
        self.assertEqual(last["kind"], "ANOMALIA SOLO SP")

    def test_positive_simultaneous_signal(self):
        returns = self.base + [0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        self.assertEqual(rows[-1]["signal"], 1)
        self.assertEqual(rows[-1]["kind"], "ANOMALIA POSITIVA SIMULTANEA")

    def test_threshold_parameter_changes_detection(self):
        returns = self.base + [0.006]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows_low = ad.build_rows(sp_closes, nq_closes, window=20, threshold=2.0)
        rows_high = ad.build_rows(sp_closes, nq_closes, window=20, threshold=50.0)
        self.assertEqual(rows_low[-1]["signal"], 1)
        self.assertEqual(rows_high[-1]["signal"], 0)

    def test_insufficient_history_raises(self):
        returns = self.base[:5]
        epochs, sp_closes = make_series(returns)
        _, nq_closes = make_series(returns)
        with self.assertRaises(ad.DetectorError):
            ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)

    def test_validate_rows_detects_incoherent_signal(self):
        returns = self.base + [self.shock]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        bad = [dict(r) for r in rows]
        bad[-1]["signal"] = 1  # dice positiva, pero las banderas son negativas
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(bad, 3.0)

    def test_validate_rows_rejects_unordered_rows(self):
        returns = self.base + [self.shock]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(list(reversed(rows)), 3.0)

    def test_build_rows_rejects_gap_in_window(self):
        # 60 retornos suaves + choque, con una vela borrada justo antes del choque:
        # la ventana de 20 retornos queda incompleta y no se publica una senal
        # inventada en la ultima vela.
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(60)] + [self.shock]
        epochs, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        del sp_closes[epochs[-3]]
        del nq_closes[epochs[-3]]
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        self.assertTrue(rows)
        self.assertTrue(all(r["epoch"] != epochs[-1] for r in rows))
        self.assertTrue(all(r["signal"] == 0 for r in rows[-5:]))

    def test_alignment_uses_common_timestamps_only(self):
        # NQ pierde una vela: la fila de esa vela no existe y el retorno siguiente
        # de NQ usa el cierre de la vela anterior disponible en la serie comun.
        returns = self.base + [self.shock]
        epochs, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        del nq_closes[epochs[5]]
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        row_epochs = [r["epoch"] for r in rows]
        self.assertNotIn(epochs[5], row_epochs)
        self.assertEqual(row_epochs, sorted(row_epochs))


class ExtendedSignalTests(unittest.TestCase):
    def test_extended_signal_when_classic_z_is_masked(self):
        epochs, sp_closes, nq_closes, ranges = masked_series()
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=ranges, nq_ranges=ranges, extended=True,
        )
        last = rows[-1]
        self.assertEqual(last["signal"], 0)          # la base no la ve
        self.assertLess(abs(last["sp_z"]), 3.0)
        self.assertEqual(last["ext_signal"], 1)      # la extendida si
        self.assertGreater(last["sp_rz"], 4.0)
        self.assertGreater(last["nq_rz"], 4.0)
        self.assertAlmostEqual(last["sp_range_ratio"], 3.0, places=6)
        self.assertIn("EXTENDIDA", last["ext_kind"])

    def test_extended_signal_requires_range_data(self):
        _, sp_closes, nq_closes, ranges = masked_series()
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0, extended=True)
        self.assertEqual(rows[-1]["ext_signal"], 0)
        self.assertIsNone(rows[-1]["sp_range_ratio"])

    def test_extended_signal_requires_expanded_range(self):
        _, sp_closes, nq_closes, ranges = masked_series()
        flat = {epoch: 1.0 for epoch in ranges}
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=flat, nq_ranges=flat, extended=True,
        )
        self.assertEqual(rows[-1]["ext_signal"], 0)
        self.assertLess(rows[-1]["sp_range_ratio"], 1.5)

    def test_extended_signal_requires_minimum_move_size(self):
        _, sp_closes, nq_closes, ranges = masked_series(shock=0.0025)
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=ranges, nq_ranges=ranges, extended=True,
        )
        self.assertEqual(rows[-1]["ext_signal"], 0)  # NQ 0.25 % < 0.30 %

    def test_extended_signal_can_be_disabled(self):
        _, sp_closes, nq_closes, ranges = masked_series()
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=ranges, nq_ranges=ranges, extended=False,
        )
        self.assertTrue(all(r["ext_signal"] == 0 for r in rows))

    def test_extended_never_replaces_core_signal(self):
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        epochs, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        self.assertEqual(rows[-1]["signal"], -1)
        self.assertEqual(rows[-1]["ext_signal"], 0)

    def test_validate_rows_detects_extended_over_core(self):
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        bad = [dict(r) for r in rows]
        bad[-1]["ext_signal"] = 1
        bad[-1]["ext_kind"] = ad.EXT_SIGNAL_TEXT[1]
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(bad, 3.0)

    def test_validate_rows_detects_incoherent_extended(self):
        _, sp_closes, nq_closes, ranges = masked_series()
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=ranges, nq_ranges=ranges, extended=True,
        )
        bad = [dict(r) for r in rows]
        bad[-1]["ext_signal"] = -1
        bad[-1]["ext_kind"] = ad.EXT_SIGNAL_TEXT[-1]
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(bad, 3.0)


class WideSignalTests(unittest.TestCase):
    """Senal ampliada (WIDE): mayor de Z clasica o robusta >= 2.8, con filtros de tamano y rango."""

    def wide_series(self, sp_shock: float = 0.0030, nq_shock: float = 0.0038):
        base = [0.001 if i % 2 == 0 else -0.001 for i in range(50)]
        sp_ret = base + [sp_shock]
        nq_ret = base + [nq_shock]
        epochs, sp_closes = make_series(sp_ret, start_price=5000.0)
        _, nq_closes = make_series(nq_ret, start_price=20000.0)
        ranges = {epoch: 1.0 for epoch in epochs}
        ranges[epochs[-1]] = 3.0
        return epochs, sp_closes, nq_closes, ranges

    def build(self, sp_shock=0.0030, nq_shock=0.0038, extended=True):
        _, sp_closes, nq_closes, ranges = self.wide_series(sp_shock, nq_shock)
        return ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=ranges, nq_ranges=ranges, extended=extended,
        )

    def test_wide_signal_between_2_8_and_3_sigma(self):
        last = self.build()[-1]
        self.assertEqual(last["signal"], 0)
        self.assertLess(abs(last["sp_z"]), 3.0)
        self.assertGreaterEqual(abs(last["sp_z"]), 2.8)
        self.assertEqual(last["ext_signal"], 0)
        self.assertLess(abs(last["sp_rz"]), 4.0)
        self.assertEqual(last["wide_signal"], 1)
        self.assertIn("AMPLIADA", last["wide_kind"])

    def test_wide_signal_requires_minimum_move_size(self):
        # NQ 0.30 % < 0.35 %: no cumple el tamano minimo de la ampliada.
        last = self.build(sp_shock=0.0030, nq_shock=0.0030)[-1]
        self.assertEqual(last["wide_signal"], 0)

    def test_wide_signal_requires_expanded_range(self):
        _, sp_closes, nq_closes, ranges = self.wide_series()
        flat = {epoch: 1.0 for epoch in ranges}
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=flat, nq_ranges=flat, extended=True,
        )
        self.assertEqual(rows[-1]["wide_signal"], 0)

    def test_wide_signal_can_be_disabled(self):
        rows = self.build(extended=False)
        self.assertTrue(all(r["wide_signal"] == 0 for r in rows))

    def test_wide_never_replaces_core_or_extended(self):
        rows = self.build()
        for r in rows:
            if r["signal"] != 0 or r["ext_signal"] != 0:
                self.assertEqual(r["wide_signal"], 0)
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        self.assertEqual(rows[-1]["signal"], -1)
        self.assertEqual(rows[-1]["wide_signal"], 0)

    def test_validate_rows_detects_incoherent_wide(self):
        rows = self.build()
        bad = [dict(r) for r in rows]
        bad[-1]["wide_signal"] = -1
        bad[-1]["wide_kind"] = ad.WIDE_SIGNAL_TEXT[-1]
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(bad, 3.0)

    def test_validate_rows_detects_wide_over_extended(self):
        rows = self.build()
        bad = [dict(r) for r in rows]
        bad[-1]["wide_signal"] = 1
        bad[-1]["wide_kind"] = ad.WIDE_SIGNAL_TEXT[1]
        bad[-1]["signal"] = 1
        bad[-1]["kind"] = ad.SIGNAL_TEXT[1]
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(bad, 3.0)


class StrongSignalTests(unittest.TestCase):
    """Senal fuerte (STRONG): movimiento grande >= 0.35 % / 0.50 %, rango >= 1.5x y evidencia >= 1.5 sigma."""

    def strong_series(self, sp_shock: float = 0.0036, nq_shock: float = 0.0051, base_amp: float = 0.002):
        base = [base_amp if i % 2 == 0 else -base_amp for i in range(50)]
        epochs, sp_closes = make_series(base + [sp_shock], start_price=5000.0)
        _, nq_closes = make_series(base + [nq_shock], start_price=20000.0)
        ranges = {epoch: 1.0 for epoch in epochs}
        ranges[epochs[-1]] = 3.0
        return epochs, sp_closes, nq_closes, ranges

    def build(self, sp_shock=0.0036, nq_shock=0.0051, base_amp=0.002, extended=True):
        _, sp_closes, nq_closes, ranges = self.strong_series(sp_shock, nq_shock, base_amp)
        return ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=ranges, nq_ranges=ranges, extended=extended,
        )

    def test_strong_signal_with_large_move_and_moderate_z(self):
        last = self.build()[-1]
        self.assertEqual(last["signal"], 0)
        self.assertEqual(last["ext_signal"], 0)
        self.assertEqual(last["wide_signal"], 0)
        self.assertEqual(last["strong_signal"], 1)
        self.assertLess(abs(last["sp_z"]), 2.8)
        self.assertLess(abs(last["nq_z"]), 2.8)
        self.assertGreaterEqual(abs(last["sp_z"]), 1.5)
        self.assertGreaterEqual(abs(last["nq_z"]), 1.5)
        self.assertAlmostEqual(last["sp_range_ratio"], 3.0, places=6)
        self.assertIn("FUERTE", last["strong_kind"])

    def test_strong_requires_range_data(self):
        _, sp_closes, nq_closes, _ = self.strong_series()
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0, extended=True)
        self.assertEqual(rows[-1]["strong_signal"], 0)

    def test_strong_requires_expanded_range(self):
        _, sp_closes, nq_closes, ranges = self.strong_series()
        flat = {epoch: 1.0 for epoch in ranges}
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=flat, nq_ranges=flat, extended=True,
        )
        self.assertEqual(rows[-1]["strong_signal"], 0)

    def test_strong_requires_minimum_move_size(self):
        # SP 0.34 % < 0.35 %: no cumple el tamano minimo de la fuerte.
        last = self.build(sp_shock=0.0034)[-1]
        self.assertEqual(last["strong_signal"], 0)

    def test_strong_requires_moderate_evidence(self):
        # Base mas volatil: la Z clasica y robusta quedan por debajo de 1.5.
        last = self.build(base_amp=0.003)[-1]
        self.assertEqual(last["strong_signal"], 0)

    def test_strong_can_be_disabled(self):
        rows = self.build(extended=False)
        self.assertTrue(all(r["strong_signal"] == 0 for r in rows))

    def test_strong_never_replaces_other_signals(self):
        rows = self.build()
        for r in rows:
            if r["signal"] != 0 or r["ext_signal"] != 0 or r["wide_signal"] != 0:
                self.assertEqual(r["strong_signal"], 0)
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        self.assertEqual(rows[-1]["signal"], -1)
        self.assertEqual(rows[-1]["strong_signal"], 0)

    def test_validate_rows_detects_incoherent_strong(self):
        rows = self.build()
        bad = [dict(r) for r in rows]
        bad[-1]["strong_signal"] = -1
        bad[-1]["strong_kind"] = ad.STRONG_SIGNAL_TEXT[-1]
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(bad, 3.0)

    def test_validate_rows_detects_strong_over_wide(self):
        rows = self.build()
        bad = [dict(r) for r in rows]
        bad[-1]["wide_signal"] = 1
        bad[-1]["wide_kind"] = ad.WIDE_SIGNAL_TEXT[1]
        with self.assertRaises(ad.DetectorError):
            ad.validate_rows(bad, 3.0)

    def test_atas_payload_and_json_mark_strong_tier(self):
        rows = self.build()
        payload = ad.render_atas_payload(rows)
        parts = [p for p in payload.strip().split(";") if p]
        self.assertTrue(parts)
        self.assertEqual(parts[-1].split("|")[7], "STRONG")
        self.assertEqual(int(parts[-1].split("|")[1]), 1)
        meta = {
            "version": ad.VERSION, "sp_symbol": "x", "nq_symbol": "y", "interval": "5m",
            "window": 20, "threshold": 3.0, "bar_seconds": 300,
            "generated_utc": "2026-01-01T00:00:00Z",
        }
        data = ad.json.loads(ad.render_json(rows, meta))
        self.assertEqual(data["counts"]["strong_simultaneous"], 1)
        self.assertEqual(len(data["strong_signals"]), 1)
        report = ad.render_report(rows, meta, last=5)
        self.assertIn("FUERTE", report)


class OutputTests(unittest.TestCase):
    def test_csv_roundtrip_and_header(self):
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        meta = {
            "version": ad.VERSION,
            "sp_symbol": "^GSPC",
            "nq_symbol": "^NDX",
            "interval": "5m",
            "window": 20,
            "threshold": 3.0,
            "bar_seconds": 300,
            "generated_utc": "2026-12-25T00:00:00Z",
        }
        text = ad.render_csv(rows, meta)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("# detector="))
        self.assertIn("threshold=3.0", lines[0])
        reader = list(csv.DictReader(io.StringIO("\n".join(lines[1:]))))
        self.assertEqual(len(reader), len(rows))
        self.assertEqual(list(reader[0].keys()), ad.CSV_COLUMNS)
        last = reader[-1]
        self.assertEqual(int(last["signal"]), -1)
        self.assertEqual(int(last["utc_epoch"]), rows[-1]["epoch"])
        self.assertAlmostEqual(float(last["sp_z"]), rows[-1]["sp_z"], places=5)
        self.assertAlmostEqual(float(last["nq_return"]), rows[-1]["nq_return"], places=7)
        for key in ("sp_upper", "sp_lower", "nq_upper", "nq_lower", "wide_signal", "strong_signal"):
            self.assertIn(key, ad.CSV_COLUMNS)
            self.assertIn(key, last)
        for key in ("sp_upper", "sp_lower", "nq_upper", "nq_lower"):
            self.assertAlmostEqual(float(last[key]), rows[-1][key], places=7)
        self.assertEqual(int(last["wide_signal"]), rows[-1]["wide_signal"])
        self.assertEqual(int(last["strong_signal"]), rows[-1]["strong_signal"])

    def test_report_contains_detector_fields(self):
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        meta = {
            "version": ad.VERSION,
            "sp_symbol": "^GSPC",
            "nq_symbol": "^NDX",
            "interval": "5m",
            "window": 20,
            "threshold": 3.0,
            "bar_seconds": 300,
            "generated_utc": "2026-12-25T00:00:00Z",
        }
        report = ad.render_report(rows, meta, last=5)
        self.assertIn("ANOMALIA NEGATIVA SIMULTANEA", report)
        self.assertIn("SP Return:", report)
        self.assertIn("NQ Z:", report)

    def test_atas_payload_lists_only_signals(self):
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        _, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
        payload = ad.render_atas_payload(rows)
        parts = [p for p in payload.strip().split(";") if p]
        signals = [r for r in rows if r["signal"] != 0]
        self.assertEqual(len(parts), len(signals))
        fields = parts[-1].split("|")
        self.assertEqual(len(fields), 8)
        self.assertEqual(fields[7], "CORE")
        last = signals[-1]
        self.assertEqual(int(fields[0]), last["epoch"])
        self.assertEqual(int(fields[1]), last["signal"])
        self.assertAlmostEqual(float(fields[2]), last["sp_z"], places=3)
        self.assertAlmostEqual(float(fields[3]), last["nq_z"], places=3)
        self.assertAlmostEqual(float(fields[4]), last["sp_return"], places=7)
        self.assertAlmostEqual(float(fields[5]), last["nq_return"], places=7)
        self.assertEqual(fields[6], last["et"])

    def test_atas_payload_marks_wide_tier(self):
        base = [0.001 if i % 2 == 0 else -0.001 for i in range(50)]
        epochs, sp_closes = make_series(base + [0.0030], start_price=5000.0)
        _, nq_closes = make_series(base + [0.0038], start_price=20000.0)
        ranges = {epoch: 1.0 for epoch in epochs}
        ranges[epochs[-1]] = 3.0
        rows = ad.build_rows(
            sp_closes, nq_closes, window=20, threshold=3.0,
            sp_ranges=ranges, nq_ranges=ranges, extended=True,
        )
        payload = ad.render_atas_payload(rows)
        parts = [p for p in payload.strip().split(";") if p]
        self.assertTrue(parts)
        self.assertEqual(parts[-1].split("|")[7], "WIDE")
        self.assertEqual(int(parts[-1].split("|")[1]), 1)
        data = ad.json.loads(ad.render_json(rows, {"version": ad.VERSION, "sp_symbol": "x", "nq_symbol": "y", "interval": "5m", "window": 20, "threshold": 3.0, "bar_seconds": 300, "generated_utc": "2026-01-01T00:00:00Z"}))
        self.assertEqual(data["counts"]["wide_simultaneous"], 1)
        self.assertEqual(len(data["wide_signals"]), 1)


class RunTests(unittest.TestCase):
    def _closes_with_incomplete_last_bar(self):
        # 31 retornos: 30 suaves + choque negativo. La vela siguiente (sin cerrar)
        # tiene un retorno positivo fuerte que, si se usara, daria otra senal.
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02, 0.02]
        epochs, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        now_epoch = epochs[-1] + 150  # la ultima vela (epochs[-1]) sigue abierta
        return sp_closes, nq_closes, now_epoch, epochs

    def test_run_discards_incomplete_bar_and_writes_all_files(self):
        sp_closes, nq_closes, now_epoch, epochs = self._closes_with_incomplete_last_bar()
        with tempfile.TemporaryDirectory() as tmp:
            args = ad.parse_args(["--out-dir", tmp, "--quiet", "--session", "all"])
            with mock.patch.object(
                ad, "fetch_bars",
                side_effect=[bars_from_closes(sp_closes), bars_from_closes(nq_closes)],
            ):
                result = ad.run(args, now_epoch=now_epoch)

            self.assertEqual(result["meta"]["incomplete_bars_dropped"], 2)
            self.assertTrue(result["meta"]["extended"])
            self.assertEqual(result["meta"]["session"], "all")
            self.assertEqual(result["rows"][-1]["epoch"], epochs[-2])
            self.assertEqual(result["rows"][-1]["signal"], -1)
            self.assertEqual(result["meta"]["bar_seconds"], 300)

            out = Path(tmp)
            for name in ("signals.csv", "signals.json", "report.txt", "atas_senales.txt"):
                self.assertTrue((out / name).exists(), name)
            payload = (out / "atas_senales.txt").read_text(encoding="utf-8").strip()
            self.assertEqual(len([p for p in payload.split(";") if p]), 1)
            self.assertIn("Velas incompletas descartadas", (out / "report.txt").read_text(encoding="utf-8"))

    def test_run_keeps_working_without_incomplete_bars(self):
        returns = [0.0002 if i % 2 == 0 else -0.0002 for i in range(30)] + [-0.02]
        epochs, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        now_epoch = epochs[-1] + 300  # todas las velas cerraron
        with tempfile.TemporaryDirectory() as tmp:
            args = ad.parse_args(["--out-dir", tmp, "--quiet", "--session", "all"])
            with mock.patch.object(
                ad, "fetch_bars",
                side_effect=[bars_from_closes(sp_closes), bars_from_closes(nq_closes)],
            ):
                result = ad.run(args, now_epoch=now_epoch)
            self.assertEqual(result["meta"]["incomplete_bars_dropped"], 0)
            self.assertEqual(result["rows"][-1]["signal"], -1)

    def test_run_all_incomplete_raises(self):
        returns = [0.0002] * 25
        epochs, sp_closes = make_series(returns, start_price=5000.0)
        _, nq_closes = make_series(returns, start_price=20000.0)
        now_epoch = epochs[0] + 10  # ninguna vela cerro
        with tempfile.TemporaryDirectory() as tmp:
            args = ad.parse_args(["--out-dir", tmp, "--quiet", "--session", "all"])
            with mock.patch.object(
                ad, "fetch_bars",
                side_effect=[bars_from_closes(sp_closes), bars_from_closes(nq_closes)],
            ):
                with self.assertRaises(ad.DetectorError):
                    ad.run(args, now_epoch=now_epoch)

    def test_main_reports_permission_error_without_traceback(self):
        buffer = io.StringIO()
        with mock.patch.object(ad, "run", side_effect=PermissionError("Acceso denegado")):
            with contextlib.redirect_stdout(buffer):
                code = ad.main([])
        self.assertEqual(code, 1)
        self.assertIn("ERROR: sin permiso de escritura", buffer.getvalue())

    def test_main_reports_detector_error(self):
        buffer = io.StringIO()
        with mock.patch.object(ad, "run", side_effect=ad.DetectorError("sin red")):
            with contextlib.redirect_stdout(buffer):
                code = ad.main([])
        self.assertEqual(code, 1)
        self.assertIn("ERROR: sin red", buffer.getvalue())


class WriteOutputsTests(unittest.TestCase):
    def test_write_outputs_creates_all_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ad._write_outputs({root / "a.txt": "A", root / "sub" / "b.txt": "B"})
            self.assertEqual((root / "a.txt").read_text(encoding="utf-8"), "A")
            self.assertEqual((root / "sub" / "b.txt").read_text(encoding="utf-8"), "B")
            self.assertEqual(sorted(p.name for p in root.rglob("*.tmp")), [])

    def test_write_outputs_leaves_old_files_if_staging_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "a.txt"
            good.write_text("old", encoding="utf-8")
            blocked = root / "blocked"
            blocked.write_text("soy un archivo", encoding="utf-8")
            with self.assertRaises(OSError):
                ad._write_outputs({good: "new", blocked / "b.txt": "data"})
            self.assertEqual(good.read_text(encoding="utf-8"), "old")
            self.assertEqual(sorted(p.name for p in root.rglob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
