#!/usr/bin/env python3
"""Backtest del detector de anomalias: logica base (v1.2) vs logica optimizada (v1.5).

Descarga velas OHLCV reales de Yahoo (MES=F y MNQ=F), aplica el mismo filtro de
sesion que el detector y compara:

  - Senales base (Z clasica de 20 retornos previos, +-3 sigma, ambos indices),
    extendidas (Z robusta >= 4.0 + tamano minimo + rango expandido), ampliadas
    (mayor de Z clasica o robusta >= 2.8 + mismo tamano y rango) y fuertes
    (movimiento grande >= 0.35 % / 0.50 %, rango >= 1.5x y evidencia >= 1.5 sigma).
  - Movimientos relevantes: velas con ambos indices en el mismo sentido,
    |retorno SP| >= 0.35 % y |retorno NQ| >= 0.50 %.
  - Precision y recall frente a esos movimientos, senales pequenas, continuacion
    posterior (no se afirma capacidad predictiva), mitades del periodo y
    temporalidades de 5m, 15m y 1h.
  - Control de causalidad: las senales calculadas con datos truncados coinciden
    con las del calculo completo (sin repintado).

Uso:
  python tools/backtest_detector.py                  # 5m + 15m + 1h, escribe signals/backtest.json
  python tools/backtest_detector.py --interval 5m --rango 60d
  python tools/backtest_detector.py --json signals/backtest.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DETECTOR_DIR = PROJECT_ROOT / "detector"
if str(DETECTOR_DIR) not in sys.path:
    sys.path.insert(0, str(DETECTOR_DIR))

import anomaly_detector as ad  # noqa: E402

CACHE_DIR = Path(tempfile.gettempdir()) / "anomalias_backtest_cache"
CACHE_MAX_AGE = 6 * 3600
EVENT_MIN_SP = 0.0035
EVENT_MIN_NQ = 0.0050
RELEVANT_SP = 0.0020
RELEVANT_NQ = 0.0030
SMALL_SP = 0.0010
SMALL_NQ = 0.0015
FORWARD_BARS = 6


class BacktestError(Exception):
    """Error controlado del backtest."""


# --------------------------------------------------------------------------- #
# Datos
# --------------------------------------------------------------------------- #

def fetch_bars_cached(symbol: str, interval: str, range_: str, timeout: float = 30.0) -> dict[int, dict]:
    """Velas OHLCV de Yahoo con cache temporal (6 h)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"ohlcv_{symbol.replace('=', '_')}_{interval}_{range_}.json"
    if cache_file.exists() and time.time() - cache_file.stat().st_mtime < CACHE_MAX_AGE:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
    else:
        url = ad.YAHOO_URL.format(symbol=urllib.parse.quote(symbol), interval=interval, range=range_)
        request = urllib.request.Request(url, headers=ad.HTTP_HEADERS)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = json.loads(response.read().decode("utf-8"))
        cache_file.write_text(json.dumps(raw), encoding="utf-8")

    chart = raw.get("chart") or {}
    if chart.get("error"):
        raise BacktestError(f"Yahoo devolvio un error para {symbol}: {chart['error']}")
    results = chart.get("result") or []
    if not results:
        raise BacktestError(f"Yahoo no devolvio datos para {symbol}")
    result = results[0]
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []

    def pick(values, index: int):
        if index >= len(values) or values[index] is None:
            return None
        value = float(values[index])
        return value if value == value and abs(value) != float("inf") else None

    out: dict[int, dict] = {}
    for index, stamp in enumerate(timestamps):
        close = pick(closes, index)
        if close is None or close <= 0:
            continue
        out[int(stamp)] = {"close": close, "high": pick(highs, index), "low": pick(lows, index)}
    if not out:
        raise BacktestError(f"Yahoo no devolvio cierres validos para {symbol}")
    return out


def prepare_rows(interval: str, range_: str, session: str = "rth") -> tuple[list[dict], list[dict], int]:
    """Devuelve (filas_base, filas_optimizadas, segundos_por_vela)."""
    bar_seconds = ad.interval_to_seconds(interval)
    now = int(time.time())
    raw_sp = fetch_bars_cached(ad.DEFAULT_SYMBOLS["SP"], interval, range_)
    raw_nq = fetch_bars_cached(ad.DEFAULT_SYMBOLS["NQ"], interval, range_)
    sp_bars, _ = ad.filter_complete_bars(raw_sp, bar_seconds, now)
    nq_bars, _ = ad.filter_complete_bars(raw_nq, bar_seconds, now)
    sp_bars, _ = ad.filter_session(sp_bars, session)
    nq_bars, _ = ad.filter_session(nq_bars, session)
    sp_closes = {stamp: bar["close"] for stamp, bar in sp_bars.items()}
    nq_closes = {stamp: bar["close"] for stamp, bar in nq_bars.items()}
    sp_ranges = ad.range_from_bars(sp_bars)
    nq_ranges = ad.range_from_bars(nq_bars)
    base_rows = ad.build_rows(
        sp_closes, nq_closes, bar_seconds=bar_seconds, extended=False,
        sp_ranges=sp_ranges, nq_ranges=nq_ranges,
    )
    new_rows = ad.build_rows(
        sp_closes, nq_closes, bar_seconds=bar_seconds, extended=True,
        sp_ranges=sp_ranges, nq_ranges=nq_ranges,
    )
    return base_rows, new_rows, bar_seconds


# --------------------------------------------------------------------------- #
# Metricas
# --------------------------------------------------------------------------- #

def is_event(row: dict) -> bool:
    return (
        row["sp_return"] * row["nq_return"] > 0
        and abs(row["sp_return"]) >= EVENT_MIN_SP
        and abs(row["nq_return"]) >= EVENT_MIN_NQ
    )


def is_small(row: dict) -> bool:
    return abs(row["sp_return"]) < SMALL_SP and abs(row["nq_return"]) < SMALL_NQ


def is_relevant(row: dict) -> bool:
    """Movimiento simultaneo real: mismo sentido y |ret SP| >= 0.20 % y |ret NQ| >= 0.30 %."""
    return (
        row["sp_return"] * row["nq_return"] > 0
        and abs(row["sp_return"]) >= RELEVANT_SP
        and abs(row["nq_return"]) >= RELEVANT_NQ
    )


def _tier_metrics(rows: list[dict], sigs: list[dict], events: list[dict], pct) -> dict:
    caught = [r for r in sigs if is_event(r)]
    relevant = [r for r in sigs if is_relevant(r)]
    return {
        "count": len(sigs),
        "positive": sum(1 for r in sigs if _signal_value(r) > 0),
        "negative": sum(1 for r in sigs if _signal_value(r) < 0),
        "events_caught": len(caught),
        "event_precision_pct": pct(len(caught), len(sigs)),
        "event_recall_pct": pct(len(caught), len(events)),
        "relevant_signals": len(relevant),
        "relevant_precision_pct": pct(len(relevant), len(sigs)),
        "small_moves": sum(1 for r in sigs if is_small(r)),
    }


def _signal_value(row: dict) -> int:
    if row["signal"] != 0:
        return row["signal"]
    if row.get("ext_signal", 0) != 0:
        return row["ext_signal"]
    if row.get("wide_signal", 0) != 0:
        return row["wide_signal"]
    return row.get("strong_signal", 0)


def metrics(rows: list[dict]) -> dict:
    core = [r for r in rows if r["signal"] != 0]
    ext = [r for r in rows if r["signal"] == 0 and r.get("ext_signal", 0) != 0]
    wide = [r for r in rows if r["signal"] == 0 and r.get("ext_signal", 0) == 0 and r.get("wide_signal", 0) != 0]
    strong = [
        r for r in rows
        if r["signal"] == 0 and r.get("ext_signal", 0) == 0 and r.get("wide_signal", 0) == 0
        and r.get("strong_signal", 0) != 0
    ]
    events = [r for r in rows if is_event(r)]
    missed = [r for r in events if r["signal"] == 0]
    missed_caught = [r for r in missed if _signal_value(r) != 0]
    index_by_epoch = {r["epoch"]: i for i, r in enumerate(rows)}

    def continuation(signal_rows: list[dict], bars: int) -> float | None:
        values = []
        for r in signal_rows:
            i = index_by_epoch[r["epoch"]]
            value = _signal_value(r)
            if i + bars >= len(rows) or value == 0:
                continue
            # Retorno acumulado de las `bars` velas siguientes a la senal.
            cumulative = sum(rows[j]["sp_return"] for j in range(i + 1, i + bars + 1))
            values.append(cumulative * value > 0)
        return (100.0 * sum(values) / len(values)) if values else None

    def pct(part: int, total: int) -> float:
        return round(100.0 * part / total, 4) if total else 0.0

    def with_cont(block: dict, sigs: list[dict]) -> dict:
        block["next6_same_direction_pct"] = continuation(sigs, FORWARD_BARS)
        return block

    def signals_json(sigs: list[dict]) -> list[dict]:
        items = []
        for r in sigs:
            value = _signal_value(r)
            items.append({
                "et": r["et"],
                "utc": r["utc"],
                "signal": value,
                "sp_return": round(r["sp_return"], 8),
                "nq_return": round(r["nq_return"], 8),
                "sp_z": round(r["sp_z"], 3),
                "nq_z": round(r["nq_z"], 3),
                "sp_rz": round(r["sp_rz"], 3),
                "nq_rz": round(r["nq_rz"], 3),
                "sp_range_ratio": round(r["sp_range_ratio"], 3),
                "nq_range_ratio": round(r["nq_range_ratio"], 3),
                "event": is_event(r),
                "relevant": is_relevant(r),
            })
        return items

    all_sigs = core + ext + wide + strong
    all_events_caught = len([r for r in all_sigs if is_event(r)])
    all_relevant = len([r for r in all_sigs if is_relevant(r)])
    return {
        "bars": len(rows),
        "range": [rows[0]["utc"], rows[-1]["utc"]] if rows else [],
        "events": len(events),
        "core": with_cont(_tier_metrics(rows, core, events, pct), core),
        "extended": with_cont(
            dict(_tier_metrics(rows, ext, events, pct), signals=signals_json(ext)), ext
        ),
        "wide": with_cont(
            dict(_tier_metrics(rows, wide, events, pct), signals=signals_json(wide)), wide
        ),
        "strong": with_cont(
            dict(_tier_metrics(rows, strong, events, pct), signals=signals_json(strong)), strong
        ),
        "combined": {
            "count": len(all_sigs),
            "events_caught": all_events_caught,
            "event_precision_pct": pct(all_events_caught, len(all_sigs)),
            "event_recall_pct": pct(all_events_caught, len(events)),
            "relevant_signals": all_relevant,
            "relevant_precision_pct": pct(all_relevant, len(all_sigs)),
            "small_moves": sum(1 for r in all_sigs if is_small(r)),
        },
        "missed_events_by_core": len([r for r in events if r["signal"] == 0]),
        "missed_events_caught_by_extended": len([r for r in missed if r.get("ext_signal", 0) != 0]),
        "missed_events_caught_by_wide": len([r for r in missed if r.get("wide_signal", 0) != 0]),
        "missed_events_caught_by_strong": len([r for r in missed if r.get("strong_signal", 0) != 0]),
        "missed_events_caught_by_extended_and_wide": len(missed_caught),
        "missed_event_times": [r["et"] for r in missed],
    }


def halves_check(rows: list[dict]) -> list[dict]:
    mid = len(rows) // 2
    return [metrics(rows[:mid]), metrics(rows[mid:])]


def no_repaint_check(interval: str, range_: str, session: str) -> dict:
    """Comprueba causalidad: truncar las ultimas 10 velas no cambia las senales anteriores."""
    bar_seconds = ad.interval_to_seconds(interval)
    now = int(time.time())
    raw_sp = fetch_bars_cached(ad.DEFAULT_SYMBOLS["SP"], interval, range_)
    raw_nq = fetch_bars_cached(ad.DEFAULT_SYMBOLS["NQ"], interval, range_)
    sp_bars, _ = ad.filter_complete_bars(raw_sp, bar_seconds, now)
    nq_bars, _ = ad.filter_complete_bars(raw_nq, bar_seconds, now)
    sp_bars, _ = ad.filter_session(sp_bars, session)
    nq_bars, _ = ad.filter_session(nq_bars, session)
    cut = 10

    def build(sp_map: dict, nq_map: dict) -> list[dict]:
        sp_closes = {s: b["close"] for s, b in sp_map.items()}
        nq_closes = {s: b["close"] for s, b in nq_map.items()}
        return ad.build_rows(
            sp_closes, nq_closes, bar_seconds=bar_seconds, extended=True,
            sp_ranges=ad.range_from_bars(sp_map), nq_ranges=ad.range_from_bars(nq_map),
        )

    full = build(sp_bars, nq_bars)
    common = sorted(set(sp_bars) & set(nq_bars))
    last_epochs = set(common[-cut:])
    part_sp = {s: b for s, b in sp_bars.items() if s not in last_epochs}
    part_nq = {s: b for s, b in nq_bars.items() if s not in last_epochs}
    part = build(part_sp, part_nq)
    compare_keys = ("epoch", "signal", "ext_signal", "wide_signal", "strong_signal", "sp_z", "nq_z", "sp_rz", "nq_rz")
    part_set = {tuple(r[k] for k in compare_keys) for r in part}
    full_prefix = [r for r in full if r["epoch"] < min(last_epochs)]
    full_set = {tuple(r[k] for k in compare_keys) for r in full_prefix}
    return {
        "trimmed_bars": cut,
        "prefix_rows": len(full_prefix),
        "identical": part_set == full_set,
        "differences": len(part_set ^ full_set),
    }


def core_unchanged(rows_base: list[dict], rows_new: list[dict]) -> bool:
    """La senal base debe ser identica entre la version base y la optimizada."""
    if len(rows_base) != len(rows_new):
        return False
    keys = ("epoch", "sp_return", "sp_z", "nq_return", "nq_z", "sp_upper", "sp_lower",
            "nq_upper", "nq_lower", "sp_flag", "nq_flag", "signal", "kind")
    for a, b in zip(rows_base, rows_new):
        if tuple(a[k] for k in keys) != tuple(b[k] for k in keys):
            return False
    return True


def run_interval(interval: str, range_: str, session: str = "rth") -> dict:
    base_rows, new_rows, _ = prepare_rows(interval, range_, session)
    return {
        "interval": interval,
        "range": range_,
        "session": session,
        "core_unchanged": core_unchanged(base_rows, new_rows),
        "base": metrics(base_rows),
        "optimized": metrics(new_rows),
        "halves_optimized": halves_check(new_rows),
        "no_repaint": no_repaint_check(interval, range_, session),
    }


def print_report(result: dict) -> None:
    b = result["base"]
    o = result["optimized"]
    print(f"\n=== {result['interval']} | rango {result['range']} | sesion {result['session']} ===")
    print(f"Velas: {o['bars']} ({o['range'][0]} -> {o['range'][1]}) | eventos relevantes: {o['events']}")
    print(f"Base sin cambios: {'SI' if result['core_unchanged'] else 'NO'} | sin repintado: {'SI' if result['no_repaint']['identical'] else 'NO'}")
    for label, m in (("Base v1.2", b["core"]), ("Extendidas v1.4", o["extended"]),
                     ("Ampliadas v1.4", o["wide"]), ("Fuertes v1.5", o["strong"]),
                     ("Combinada v1.5", o["combined"])):
        cont = m.get("next6_same_direction_pct")
        cont_text = "" if cont is None else f" continua(+6 velas)={cont:.1f}%"
        print(f"  {label:16s} senales={m['count']:3d} eventos={m['events_caught']:3d} "
              f"precision={m['event_precision_pct']:5.1f}% recall={m['event_recall_pct']:5.1f}% "
              f"relevantes={m['relevant_precision_pct']:5.1f}% "
              f"pequenos={m['small_moves']}{cont_text}")
    print(f"  Eventos que la base deja pasar: {o['missed_events_by_core']} | "
          f"recuperados por extendidas: {o['missed_events_caught_by_extended']} | "
          f"recuperados por ampliadas: {o['missed_events_caught_by_wide']} | "
          f"recuperados por fuertes: {o['missed_events_caught_by_strong']} | "
          f"total: {o['missed_events_caught_by_extended_and_wide']}")
    for i, half in enumerate(result["halves_optimized"], start=1):
        print(f"  Mitad {i}: base={half['core']['count']} (eventos {half['core']['events_caught']}), "
              f"extendidas={half['extended']['count']} (eventos {half['extended']['events_caught']}), "
              f"ampliadas={half['wide']['count']} (eventos {half['wide']['events_caught']}), "
              f"fuertes={half['strong']['count']} (eventos {half['strong']['events_caught']}), "
              f"eventos totales={half['events']}")
    for item in o["extended"]["signals"]:
        print(f"    EXT  {item['et']} ET | ret {item['sp_return']:+.4f}/{item['nq_return']:+.4f} | "
              f"Z {item['sp_z']:+.2f}/{item['nq_z']:+.2f} | "
              f"Z robusta {item['sp_rz']:+.2f}/{item['nq_rz']:+.2f} | rango {item['sp_range_ratio']:.2f}x/"
              f"{item['nq_range_ratio']:.2f}x{' | EVENTO' if item['event'] else ''}")
    for item in o["wide"]["signals"]:
        print(f"    WIDE {item['et']} ET | ret {item['sp_return']:+.4f}/{item['nq_return']:+.4f} | "
              f"Z {item['sp_z']:+.2f}/{item['nq_z']:+.2f} | "
              f"Z robusta {item['sp_rz']:+.2f}/{item['nq_rz']:+.2f} | rango {item['sp_range_ratio']:.2f}x/"
              f"{item['nq_range_ratio']:.2f}x{' | EVENTO' if item['event'] else ''}")
    for item in o["strong"]["signals"]:
        print(f"    STRONG {item['et']} ET | ret {item['sp_return']:+.4f}/{item['nq_return']:+.4f} | "
              f"Z {item['sp_z']:+.2f}/{item['nq_z']:+.2f} | "
              f"Z robusta {item['sp_rz']:+.2f}/{item['nq_rz']:+.2f} | rango {item['sp_range_ratio']:.2f}x/"
              f"{item['nq_range_ratio']:.2f}x{' | EVENTO' if item['event'] else ''}")
    cont_b = b["core"]["next6_same_direction_pct"]
    cont_e = o["extended"]["next6_same_direction_pct"]
    if cont_b is not None and cont_e is not None:
        print(f"  Continuacion a 6 velas en el sentido de la senal: base {cont_b:.1f}% | extendidas {cont_e:.1f}% "
              f"(no es prediccion; se informa para no prometer anticipacion)")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compara el detector base v1.2 con el optimizado v1.5.")
    parser.add_argument("--interval", default=None, help="temporalidad (5m, 15m, 1h); por defecto prueba 5m, 15m y 1h")
    parser.add_argument("--rango", default=None, help="rango Yahoo (por defecto 60d; con 1h usa 730d)")
    parser.add_argument("--session", default=ad.DEFAULT_SESSION, choices=ad.SESSIONS)
    parser.add_argument("--json", default=str(PROJECT_ROOT / "signals" / "backtest.json"), help="archivo JSON de resultados")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.interval:
        cases = [(args.interval, args.rango or ("730d" if args.interval in ("1h", "1d") else "60d"))]
    else:
        cases = [("5m", "60d"), ("15m", "60d"), ("1h", "730d")]
    results = []
    try:
        for interval, range_ in cases:
            result = run_interval(interval, range_, args.session)
            results.append(result)
            print_report(result)
    except (BacktestError, ad.DetectorError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", flush=True)
        return 1

    payload = {
        "generated_utc": dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "detector_version": ad.VERSION,
        "event_definition": {
            "min_sp_return": EVENT_MIN_SP,
            "min_nq_return": EVENT_MIN_NQ,
            "same_direction": True,
            "note": "Movimiento relevante = vela con ambos indices en el mismo sentido y esos tamanos minimos.",
        },
        "relevant_move_definition": {
            "min_sp_return": RELEVANT_SP,
            "min_nq_return": RELEVANT_NQ,
            "same_direction": True,
            "note": "Movimiento simultaneo real que debe cumplir toda senal extendida o ampliada.",
        },
        "small_move_definition": {"sp_return_below": SMALL_SP, "nq_return_below": SMALL_NQ},
        "results": results,
    }
    out = Path(args.json)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"\nResultados guardados en: {out.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
