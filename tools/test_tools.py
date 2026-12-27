#!/usr/bin/env python3
"""Pruebas sin red de tools/: actualizar_atas.py y graficar_anomalias.py.

Ejecutar:  python -m unittest discover -s tools -v
"""

from __future__ import annotations

import contextlib
import io
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for folder in (ROOT / "detector", ROOT / "tools"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import actualizar_atas as aa  # noqa: E402
import anomaly_detector as ad  # noqa: E402
import auto_actualizar as au  # noqa: E402
import graficar_anomalias as ga  # noqa: E402


# --------------------------------------------------------------------------- #
# Datos sinteticos para la grafica
# --------------------------------------------------------------------------- #

def make_rows():
    """Filas del detector con una senal positiva y una negativa simultaneas."""
    base = [0.0002 if i % 2 == 0 else -0.0002 for i in range(25)]
    returns = base + [0.02, -0.02]
    epochs = [1_700_000_000 + i * 300 for i in range(len(returns) + 1)]
    sp_closes = {epochs[0]: 5000.0}
    nq_closes = {epochs[0]: 20000.0}
    sp_price, nq_price = 5000.0, 20000.0
    for i, r in enumerate(returns, start=1):
        sp_price *= math.exp(r)
        nq_price *= math.exp(r)
        sp_closes[epochs[i]] = sp_price
        nq_closes[epochs[i]] = nq_price
    rows = ad.build_rows(sp_closes, nq_closes, window=20, threshold=3.0)
    signals = [r["signal"] for r in rows if r["signal"] != 0]
    assert signals == [1, -1], signals
    return rows


def csv_line(r: dict) -> str:
    """Linea CSV de una fila del detector con todas las columnas de ad.CSV_COLUMNS."""
    def opt(value, spec: str) -> str:
        return "" if value is None else format(value, spec)

    return ",".join([
        str(r["epoch"]), r["utc"], r["et"],
        f"{r['sp_return']:.8f}", f"{r['sp_z']:.6f}",
        f"{r['nq_return']:.8f}", f"{r['nq_z']:.6f}",
        f"{r['sp_upper']:.8f}", f"{r['sp_lower']:.8f}",
        f"{r['nq_upper']:.8f}", f"{r['nq_lower']:.8f}",
        str(r["sp_flag"]), str(r["nq_flag"]), str(r["signal"]),
        opt(r.get("sp_rz"), ".6f"), opt(r.get("nq_rz"), ".6f"),
        opt(r.get("sp_range_ratio"), ".4f"), opt(r.get("nq_range_ratio"), ".4f"),
        str(r.get("ext_signal", 0)), str(r.get("wide_signal", 0)), str(r.get("strong_signal", 0)),
    ])


class FakeClient:
    """Cliente falso del MCP de ATAS para probar la logica sin red."""

    def __init__(self, timezones=None, fail_first_timezones=False):
        self.calls = []
        self.timezones = timezones
        self.timezones_calls = 0
        self.fail_first_timezones = fail_first_timezones
        self.added = False

    def call(self, name, arguments=None):
        arguments = arguments or {}
        self.calls.append((name, arguments))
        if name == "timezones_get":
            self.timezones_calls += 1
            if self.fail_first_timezones and self.timezones_calls == 1:
                raise aa.AtasError("no disponible")
            return self.timezones or {}
        if name == "module_get_details":
            indicators = [{"id": "ind1", "type": aa.SCRIPT_TYPE}] if self.added else []
            return {"indicators": indicators}
        if name == "scripts_add_to_chart":
            self.added = True
            return {}
        if name == "settings_patch":
            return {}
        if name == "indicators_get_values":
            return {"bars": [{"Senales recibidas": 3, "Senales marcadas": 2}]}
        return {}


# --------------------------------------------------------------------------- #
# Zonas horarias y permisos de ATAS
# --------------------------------------------------------------------------- #

class TimezoneTests(unittest.TestCase):
    def test_parse_offset_minutes(self):
        self.assertEqual(aa.parse_offset_minutes("UTC-5"), -300)
        self.assertEqual(aa.parse_offset_minutes("-05:00"), -300)
        self.assertEqual(aa.parse_offset_minutes("+05:30"), 330)
        self.assertEqual(aa.parse_offset_minutes("UTC"), 0)
        self.assertEqual(aa.parse_offset_minutes("Z"), 0)
        self.assertEqual(aa.parse_offset_minutes(-300), -300)
        for bad in ("abc", "UTCx", "+5:3", "", None, True):
            self.assertIsNone(aa.parse_offset_minutes(bad), bad)

    def test_shift_uses_exchange_offset(self):
        info = {"exchanges": [{"exchange": "CME", "offset": "UTC-5"}], "instruments": []}
        self.assertEqual(aa.chart_utc_shift_from_timezones(info), 5)

    def test_shift_instrument_offset_overrides_exchange(self):
        info = {
            "exchanges": [{"exchange": "CME", "offsetMinutes": -300}],
            "instruments": [{"instrument": "MNQ@CME", "offsetMinutes": 0}],
        }
        self.assertEqual(aa.chart_utc_shift_from_timezones(info), 0)

    def test_shift_ignores_other_instruments(self):
        info = {
            "exchanges": [{"exchange": "CME", "offset": "UTC-6"}],
            "instruments": [{"instrument": "ES@CME", "offset": "UTC-5"}],
        }
        self.assertEqual(aa.chart_utc_shift_from_timezones(info), 6)

    def test_shift_positive_offset_gives_negative_hours(self):
        info = {"exchanges": [{"exchange": "CME", "offset": "UTC+1"}]}
        self.assertEqual(aa.chart_utc_shift_from_timezones(info), -1)

    def test_shift_half_hour_is_not_supported(self):
        info = {"exchanges": [{"exchange": "CME", "offsetMinutes": 330}]}
        self.assertIsNone(aa.chart_utc_shift_from_timezones(info))

    def test_shift_autodetect_uses_local_offset(self):
        info = {"autoDetect": True, "localOffset": "UTC+2", "exchanges": []}
        self.assertEqual(aa.chart_utc_shift_from_timezones(info), -2)

    def test_shift_missing_returns_none(self):
        self.assertIsNone(aa.chart_utc_shift_from_timezones({}))
        self.assertIsNone(aa.chart_utc_shift_from_timezones(None))
        self.assertIsNone(aa.chart_utc_shift_from_timezones({"exchanges": [{"exchange": "NAS"}]}))

    def test_detect_chart_utc_shift_reads_atas(self):
        info = {"exchanges": [{"exchange": "CME", "offset": "UTC-5"}]}
        client = FakeClient(timezones=info)
        self.assertEqual(aa.detect_chart_utc_shift(client), 5)
        self.assertEqual(client.calls[0][0], "timezones_get")

    def test_detect_chart_utc_shift_retries_without_query(self):
        info = {"exchanges": [{"exchange": "CME", "offset": "UTC-4"}]}
        client = FakeClient(timezones=info, fail_first_timezones=True)
        self.assertEqual(aa.detect_chart_utc_shift(client), 4)
        self.assertEqual([c[1] for c in client.calls], [{"query": "MNQ"}, {}])


class AtasConfigTests(unittest.TestCase):
    def setUp(self):
        self.config_path = Path("AIConnect.cnf")
        self.base = {
            "IsEnabled": True,
            "Port": 4823,
            "Token": "abc",
            "AllowRead": True,
            "AllowModify": True,
            "AllowCode": True,
        }

    def test_valid_config_returns_port_and_token(self):
        port, token = aa.validate_atas_config(self.base, self.config_path)
        self.assertEqual(port, 4823)
        self.assertEqual(token, "abc")

    def test_disabled_connection_raises(self):
        config = dict(self.base, IsEnabled=False)
        with self.assertRaises(aa.AtasError):
            aa.validate_atas_config(config, self.config_path)

    def test_missing_token_or_port_raises(self):
        with self.assertRaises(aa.AtasError):
            aa.validate_atas_config(dict(self.base, Token=""), self.config_path)
        with self.assertRaises(aa.AtasError):
            aa.validate_atas_config(dict(self.base, Port=0), self.config_path)

    def test_code_permission_off_is_a_write_permission_error(self):
        config = dict(self.base, AllowCode=False)
        with self.assertRaises(aa.AtasPermissionError) as ctx:
            aa.validate_atas_config(config, self.config_path)
        self.assertIn("Code", str(ctx.exception))
        self.assertIn("permiso de escritura", str(ctx.exception))

    def test_modify_permission_off_is_a_write_permission_error(self):
        config = dict(self.base, AllowModify=False)
        with self.assertRaises(aa.AtasPermissionError) as ctx:
            aa.validate_atas_config(config, self.config_path)
        self.assertIn("Modify", str(ctx.exception))

    def test_missing_permission_keys_are_allowed_for_old_configs(self):
        config = {"IsEnabled": True, "Port": 4823, "Token": "abc"}
        self.assertEqual(aa.validate_atas_config(config, self.config_path), (4823, "abc"))

    def test_scripts_dir_writable_ok_and_no_probe_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "Scripts"
            scripts.mkdir()
            aa.check_scripts_dir_writable(scripts)
            self.assertEqual(list(scripts.iterdir()), [])

    def test_scripts_dir_not_writable_raises_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            not_a_dir = Path(tmp) / "Scripts"
            not_a_dir.write_text("archivo", encoding="utf-8")
            with self.assertRaises(aa.AtasPermissionError) as ctx:
                aa.check_scripts_dir_writable(not_a_dir)
            self.assertIn("permiso de escritura", str(ctx.exception))

    def test_scripts_dir_missing_raises_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(aa.AtasPermissionError):
                aa.check_scripts_dir_writable(Path(tmp) / "NoExiste")


class PayloadTests(unittest.TestCase):
    def test_count_payload_signals(self):
        self.assertEqual(aa.count_payload_signals("a|1;b|2;;"), 2)
        self.assertEqual(aa.count_payload_signals(""), 0)

    def test_read_payload_missing_and_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "no_existe.txt"
            with mock.patch.object(aa, "PAYLOAD_FILE", missing):
                with self.assertRaises(aa.AtasError):
                    aa.read_payload()
            empty = Path(tmp) / "vacio.txt"
            empty.write_text("   \n", encoding="utf-8")
            with mock.patch.object(aa, "PAYLOAD_FILE", empty):
                with self.assertRaises(aa.AtasError):
                    aa.read_payload()

    def test_read_payload_returns_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "senales.txt"
            file.write_text("123|1|2|3|4|5|2026-01-01 09:30\n", encoding="utf-8")
            with mock.patch.object(aa, "PAYLOAD_FILE", file):
                self.assertTrue(aa.read_payload().startswith("123|1|"))


class UpdateChartTests(unittest.TestCase):
    def test_update_chart_sends_utc_shift(self):
        client = FakeClient()
        info = aa.update_chart(client, "mod1", "script1", "payload", 5)
        self.assertEqual(info["recibidas"], 3)
        self.assertEqual(info["marcadas"], 2)
        add_call = [c for c in client.calls if c[0] == "scripts_add_to_chart"][-1]
        self.assertEqual(add_call[1]["settings"], {"Senales": "payload", "UtcShiftHours": 5})

    def test_update_chart_without_shift_keeps_only_signals(self):
        client = FakeClient()
        aa.update_chart(client, "mod1", "script1", "payload", None)
        add_call = [c for c in client.calls if c[0] == "scripts_add_to_chart"][-1]
        self.assertEqual(add_call[1]["settings"], {"Senales": "payload"})

    def test_update_chart_checks_received_signal_count(self):
        client = FakeClient()
        info = aa.update_chart(client, "mod1", "script1", "payload", 5, expected_signals=3)
        self.assertEqual(info["recibidas"], 3)
        with self.assertRaises(aa.AtasError):
            aa.update_chart(client, "mod1", "script1", "payload", 5, expected_signals=99)

    def test_update_chart_updates_existing_indicator_in_place(self):
        client = FakeClient()
        client.added = True
        aa.update_chart(client, "mod1", "script1", "payload", 5)
        patches = [c for c in client.calls if c[0] == "settings_patch"]
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0][1]["indicatorId"], "ind1")
        self.assertEqual(
            patches[0][1]["changes"], {"Senales": "payload", "UtcShiftHours": 5}
        )
        self.assertFalse([c for c in client.calls if c[0] == "scripts_add_to_chart"])
        self.assertFalse([c for c in client.calls if c[0] == "indicators_remove"])

    def test_update_chart_reinstalls_when_patch_fails(self):
        client = FakeClient()
        client.added = True
        original_call = client.call

        def call(name, arguments=None):
            if name == "settings_patch":
                client.calls.append((name, arguments or {}))
                raise aa.AtasError("indicador no encontrado")
            return original_call(name, arguments)

        client.call = call  # type: ignore[method-assign]
        aa.update_chart(client, "mod1", "script1", "payload", 0)
        removed = [c for c in client.calls if c[0] == "indicators_remove"]
        self.assertEqual(len(removed), 1)
        self.assertEqual(removed[0][1]["indicatorId"], "ind1")
        added = [c for c in client.calls if c[0] == "scripts_add_to_chart"]
        self.assertEqual(len(added), 1)

    def test_is_anomaly_chart_accepts_mes_and_mnq(self):
        self.assertTrue(aa.is_anomaly_chart({"type": "Chart", "instrument": {"code": "MNQ"}}))
        self.assertTrue(aa.is_anomaly_chart({"type": "Chart", "instrument": {"code": "MES"}}))
        self.assertTrue(aa.is_anomaly_chart({"type": "Chart", "title": "MNQ 1m"}))
        self.assertTrue(aa.is_anomaly_chart({"typeKey": "Chart", "title": "MES 5m"}))
        self.assertTrue(aa.is_anomaly_chart({"typeKey": "Chart", "title": "MNQ"}))
        self.assertFalse(aa.is_anomaly_chart({"type": "Chart", "instrument": {"code": "ES"}}))
        self.assertFalse(aa.is_anomaly_chart({"type": "Chart", "title": "ES 5m"}))
        self.assertFalse(aa.is_anomaly_chart({"type": "DOM", "title": "MNQ DOM"}))

    def test_anomaly_chart_modules_updates_mes_and_mnq_with_indicator(self):
        class Client:
            def call(self, name, arguments=None):
                if name == "workspace_get_overview":
                    return {
                        "selectedModuleId": "mnq",
                        "modules": [
                            {"id": "mnq", "type": "Chart", "instrument": {"code": "MNQ"}},
                            {"id": "mes", "type": "Chart", "instrument": {"code": "MES"}},
                            {"id": "es", "type": "Chart", "instrument": {"code": "ES"}},
                            {"id": "dom", "type": "DOM", "instrument": {"code": "MNQ"}},
                        ],
                    }
                if name == "module_get_details":
                    indicators = [{"type": aa.SCRIPT_TYPE}] if arguments["moduleId"] in ("mnq", "mes") else []
                    return {"indicators": indicators}
                return {}

        self.assertEqual(aa.anomaly_chart_modules(Client(), None, False), ["mnq", "mes"])

    def test_anomaly_chart_modules_falls_back_to_selected_chart(self):
        class Client:
            def call(self, name, arguments=None):
                if name == "workspace_get_overview":
                    return {
                        "selectedModuleId": "mes",
                        "modules": [
                            {"id": "mes", "type": "Chart", "instrument": {"code": "MES"}},
                            {"id": "mnq", "type": "Chart", "instrument": {"code": "MNQ"}},
                        ],
                    }
                if name == "module_get_details":
                    return {"indicators": []}
                return {}

        self.assertEqual(aa.anomaly_chart_modules(Client(), None, False), ["mes"])
        self.assertEqual(aa.anomaly_chart_modules(Client(), None, True), ["mes", "mnq"])
        self.assertEqual(aa.anomaly_chart_modules(Client(), ["mnq"], False), ["mnq"])
        self.assertEqual(aa.anomaly_chart_modules(Client(), ["es"], False), [])

    def test_anomaly_chart_modules_errors_without_mes_or_mnq(self):
        class Client:
            def call(self, name, arguments=None):
                if name == "workspace_get_overview":
                    return {"modules": [{"id": "es", "type": "Chart", "instrument": {"code": "ES"}}]}
                return {}

        with mock.patch.object(aa.time, "sleep"):
            with self.assertRaises(aa.AtasError) as ctx:
                aa.anomaly_chart_modules(Client(), None, False)
        self.assertIn("MES o MNQ", str(ctx.exception))


# --------------------------------------------------------------------------- #
# Grafica de anomalias
# --------------------------------------------------------------------------- #

class ChartSvgTests(unittest.TestCase):
    def setUp(self):
        self.rows = make_rows()

    def test_svg_has_white_background_and_two_indices(self):
        svg = ga.build_svg(self.rows, 3.0)
        self.assertIn('fill="#ffffff"', svg)
        self.assertIn("ANOMALIAS SIMULTANEAS MES / MNQ (S&amp;P 500 / NASDAQ 100)", svg)
        self.assertIn("MES (S&amp;P 500) - Anomalias estadisticas", svg)
        self.assertIn("MNQ (Nasdaq 100) - Anomalias estadisticas", svg)

    def test_svg_has_legend_like_video(self):
        svg = ga.build_svg(self.rows, 3.0)
        for text in ("SP Log Return", "NQ Log Return", "+3 Sigma", "-3 Sigma",
                     "Señal positiva", "Señal negativa", "Log Return"):
            self.assertIn(text, svg)

    def test_svg_has_channel_and_return_lines(self):
        svg = ga.build_svg(self.rows, 3.0)
        self.assertIn('stroke="#d62728"', svg)
        self.assertIn('stroke="#2ca02c"', svg)
        self.assertIn('stroke="#555555"', svg)
        self.assertIn('stroke-dasharray="6,4"', svg)
        # 2 polylines de canal + 1 de retorno por panel = 6, mas 2 de leyenda
        self.assertEqual(svg.count("<polyline"), 6)
        self.assertEqual(svg.count('stroke-dasharray="6,4"'), 4)

    def test_svg_marks_each_signal_in_both_panels(self):
        signals = [r for r in self.rows if r["signal"] != 0]
        positives = sum(1 for r in signals if r["signal"] > 0)
        negatives = sum(1 for r in signals if r["signal"] < 0)
        svg = ga.build_svg(self.rows, 3.0)
        # un triangulo de leyenda por panel + uno por panel y senal
        self.assertEqual(svg.count('fill="#00e000"'), positives * 2 + 2)
        self.assertEqual(svg.count('fill="#ff2a2a"'), negatives * 2 + 2)

    def test_threshold_label_follows_value(self):
        svg = ga.build_svg(self.rows, 3.5)
        self.assertIn("+3.5 Sigma", svg)
        self.assertIn("-3.5 Sigma", svg)

    def test_y_ticks_include_zero_and_are_ordered(self):
        ticks, decimals = ga.y_ticks(-0.021, 0.022)
        self.assertTrue(any(abs(t) < 1e-12 for t in ticks))
        self.assertEqual(ticks, sorted(ticks))
        self.assertGreaterEqual(len(ticks), 4)
        self.assertGreaterEqual(decimals, 2)
        self.assertEqual(ga.format_tick(-0.0, 3), "0.000")

    def test_build_svg_without_signals_has_no_markers(self):
        rows = [dict(r, signal=0) for r in self.rows]
        svg = ga.build_svg(rows, 3.0)
        # solo quedan los triangulos de la leyenda (uno de cada por panel)
        self.assertEqual(svg.count('fill="#00e000"'), 2)
        self.assertEqual(svg.count('fill="#ff2a2a"'), 2)

    def test_svg_has_wide_tier_and_brand(self):
        rows = [dict(r, signal=0) for r in self.rows]
        last = rows[-1]
        last["signal"] = 0
        last["ext_signal"] = 0
        last["wide_signal"] = 1
        svg = ga.build_svg(rows, 3.0)
        self.assertIn("Señal ampliada", svg)
        self.assertIn("seventeen", svg)
        # un rombo por panel para la senal ampliada
        self.assertEqual(svg.count('stroke-width="1.8"'), 2)
        self.assertEqual(svg.count('fill="#00e000"'), 2)

    def test_svg_has_strong_tier(self):
        rows = [dict(r, signal=0) for r in self.rows]
        last = rows[-1]
        last["signal"] = 0
        last["ext_signal"] = 0
        last["wide_signal"] = 0
        last["strong_signal"] = 1
        svg = ga.build_svg(rows, 3.0)
        self.assertIn("Señal fuerte", svg)
        self.assertEqual(svg.count('stroke-width="1.8"'), 2)

    def test_signal_of_priority_core_ext_wide_strong(self):
        self.assertEqual(ga.signal_of({"signal": 1, "ext_signal": 1, "wide_signal": 1, "strong_signal": 1}), (1, "CORE"))
        self.assertEqual(ga.signal_of({"signal": 0, "ext_signal": -1, "wide_signal": 1, "strong_signal": 1}), (-1, "EXT"))
        self.assertEqual(ga.signal_of({"signal": 0, "ext_signal": 0, "wide_signal": -1, "strong_signal": 1}), (-1, "WIDE"))
        self.assertEqual(ga.signal_of({"signal": 0, "ext_signal": 0, "wide_signal": 0, "strong_signal": 1}), (1, "STRONG"))
        self.assertEqual(ga.signal_of({"signal": 0}), (0, ""))


class ChartHtmlTests(unittest.TestCase):
    def setUp(self):
        self.rows = make_rows()

    def test_terminal_text_matches_video_format(self):
        text = ga.render_signals_text(self.rows, last=5)
        self.assertIn("| ANOMALIA POSITIVA SIMULTANEA", text)
        self.assertIn("| ANOMALIA NEGATIVA SIMULTANEA", text)
        self.assertIn("SP Return: ", text)
        self.assertIn("SP Z: ", text)
        self.assertIn("NQ Return: ", text)
        self.assertIn("NQ Z: ", text)
        first = text.splitlines()[0]
        self.assertRegex(first, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:00 \| ")

    def test_terminal_without_signals(self):
        rows = [dict(r, signal=0) for r in self.rows]
        self.assertIn("No hay senales", ga.render_signals_text(rows))

    def test_html_contains_terminal_and_svg(self):
        html_text = ga.render_html(self.rows, 3.0, last=5)
        self.assertIn("<!DOCTYPE html>", html_text)
        self.assertIn('<div class="terminal">', html_text)
        self.assertIn("<svg", html_text)
        self.assertIn("ANOMALIA NEGATIVA SIMULTANEA", html_text)

    def test_html_is_interactive_with_tooltip_zoom_and_brand(self):
        html_text = ga.render_html(self.rows, 3.0, last=5)
        for token in ('id="tooltip"', 'id="chart-data"', 'id="zoom-in"', 'id="zoom-out"',
                      'id="zoom-reset"', 'addEventListener("wheel"', 'updateCrosshair',
                      'Z robusta', 'range-label', 'seventeen', 'font-size: 7pt'):
            self.assertIn(token, html_text)
        self.assertIn('type="application/json"', html_text)

    def test_chart_payload_has_rows_and_panels(self):
        payload = ga.chart_payload(self.rows, 3.0)
        self.assertEqual(len(payload["panels"]), 2)
        self.assertEqual(len(payload["rows"]), len(self.rows))
        # 18 campos por vela: epoch, retornos, Z, bandas, senales, Z robusta, rangos, hora ET, fuerte
        self.assertEqual(len(payload["rows"][0]), 18)
        self.assertEqual(payload["rows"][-1][1], round(self.rows[-1]["sp_return"], 6))

    def test_filter_last_days(self):
        base = 1_700_000_000
        long_rows = [{"epoch": base + i * 86400} for i in range(30)]
        # 30 filas separadas 1 dia: los ultimos 10 dias son 11 filas (limite incluido)
        selected = ga.filter_last_days(long_rows, 10)
        self.assertEqual(len(selected), 11)
        self.assertEqual(selected[-1]["epoch"], long_rows[-1]["epoch"])
        self.assertEqual(ga.filter_last_days(long_rows, 0), long_rows)


class ChartLoadTests(unittest.TestCase):
    def _write_csv(self, path: Path, comment: str, header: str, lines: list[str]):
        path.write_text("\n".join([comment, header, *lines]) + "\n", encoding="utf-8")

    def test_load_signals_reads_rows_and_threshold(self):
        rows = make_rows()
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "signals.csv"
            comment = "# detector=x; threshold=3.5; generated_utc=2026-01-01T00:00:00Z"
            header = ",".join(ad.CSV_COLUMNS)
            lines = []
            for r in rows:
                lines.append(csv_line(r))
            self._write_csv(csv_path, comment, header, lines)
            loaded, threshold = ga.load_signals(csv_path)
            self.assertEqual(threshold, 3.5)
            self.assertEqual(len(loaded), len(rows))
            self.assertEqual(loaded[-1]["signal"], rows[-1]["signal"])
            self.assertAlmostEqual(loaded[-1]["sp_upper"], rows[-1]["sp_upper"], places=7)

    def test_load_signals_missing_bands_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "signals.csv"
            old_header = "utc_epoch,utc_iso,et_iso,sp_return,sp_z,nq_return,nq_z,sp_anomaly,nq_anomaly,signal"
            self._write_csv(csv_path, "# detector=x", old_header, ["1,2026-01-01T00:00:00Z,2026-01-01 00:00,0,0,0,0,0,0,0"])
            with self.assertRaises(ga.ChartError) as ctx:
                ga.load_signals(csv_path)
            self.assertIn("sp_upper", str(ctx.exception))

    def test_load_signals_missing_file_raises(self):
        with self.assertRaises(ga.ChartError):
            ga.load_signals(Path("no_existe_signals.csv"))

    def test_main_writes_html_and_does_not_open_browser(self):
        rows = make_rows()
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "signals.csv"
            out_path = Path(tmp) / "grafico.html"
            comment = "# detector=x; threshold=3.0"
            header = ",".join(ad.CSV_COLUMNS)
            lines = []
            for r in rows:
                lines.append(csv_line(r))
            self._write_csv(csv_path, comment, header, lines)
            buffer = io.StringIO()
            with mock.patch.object(ga.webbrowser, "open") as opened:
                with contextlib.redirect_stdout(buffer):
                    code = ga.main(["--csv", str(csv_path), "--out", str(out_path), "--no-abrir"])
            self.assertEqual(code, 0)
            self.assertTrue(out_path.exists())
            self.assertIn("<svg", out_path.read_text(encoding="utf-8"))
            opened.assert_not_called()
            self.assertIn("Grafico guardado", buffer.getvalue())

    def test_main_bad_csv_returns_1(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = ga.main(["--csv", "no_existe.csv", "--no-abrir"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR:", buffer.getvalue())


class AutoUpdateTests(unittest.TestCase):
    def test_one_cycle_runs_detector_chart_and_atas(self):
        with mock.patch.object(au, "run_step", side_effect=[0, 0, 0]) as step:
            code = au.update_once()
        self.assertEqual(code, 0)
        self.assertEqual(
            [c.args[0] for c in step.call_args_list],
            ["detector/anomaly_detector.py", "tools/graficar_anomalias.py", "tools/actualizar_atas.py"],
        )
        self.assertEqual(step.call_args_list[0].args[1], ["--quiet"])
        self.assertEqual(step.call_args_list[1].args[1], ["--no-abrir"])
        self.assertEqual(step.call_args_list[2].args[1], ["--sin-detector"])

    def test_one_cycle_with_open_chart_opens_browser(self):
        with mock.patch.object(au, "run_step", side_effect=[0, 0, 0]) as step:
            code = au.update_once(open_chart=True)
        self.assertEqual(code, 0)
        self.assertEqual(step.call_args_list[1].args[1], [])
        with mock.patch.object(au, "update_once", return_value=0) as once:
            with contextlib.redirect_stdout(io.StringIO()):
                code = au.main(["--una-vez", "--abrir"])
        self.assertEqual(code, 0)
        once.assert_called_once_with(open_chart=True)

    def test_detector_failure_stops_cycle(self):
        with mock.patch.object(au, "run_step", return_value=1) as step:
            code = au.update_once()
        self.assertEqual(code, 1)
        self.assertEqual(step.call_count, 1)

    def test_atas_failure_keeps_detector_and_chart(self):
        with mock.patch.object(au, "run_step", side_effect=[0, 0, 1]) as step:
            code = au.update_once()
        self.assertEqual(code, 0)
        self.assertEqual(step.call_count, 3)

    def test_interval_too_small_is_rejected(self):
        with mock.patch.object(au, "update_once") as once:
            with contextlib.redirect_stdout(io.StringIO()):
                code = au.main(["--intervalo", "5"])
        self.assertEqual(code, 1)
        once.assert_not_called()


if __name__ == "__main__":
    unittest.main()
