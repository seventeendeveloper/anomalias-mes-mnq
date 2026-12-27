#!/usr/bin/env python3
"""Grafica blanca e interactiva de anomalias S&P 500 / Nasdaq 100 (MES / MNQ).

Lee signals/signals.csv (lo escribe detector/anomaly_detector.py) y crea un HTML
con dos paneles, uno por indice:

  - linea gris       : Log Return de cada indice
  - rojo discontinuo : +3 Sigma (borde superior del canal)
  - verde discontinuo: -3 Sigma (borde inferior del canal)
  - triangulo lleno  : Senal base (CORE)
  - triangulo hueco  : Senal extendida (EXT)
  - rombo hueco      : Senal ampliada (WIDE)
  - cuadrado hueco   : Senal fuerte (STRONG)
  - marca de agua    : seventeen (Arial 7)

La grafica es interactiva en el navegador:
  - rueda del raton: zoom alrededor del cursor
  - arrastrar: mover la vista
  - doble clic o boton "Restablecer": ver todo el periodo
  - botones + / -: acercar y alejar
  - cursor sobre la grafica: cruz y recuadro con hora ET, tipo de senal,
    retornos, Z clasica, Z robusta y rango de cada indice.

No calcula nada nuevo: solo dibuja las columnas que escribio el detector.

Uso:
  python tools/graficar_anomalias.py
  python tools/graficar_anomalias.py --no-abrir
  python tools/graficar_anomalias.py --dias 10        # solo los ultimos 10 dias (por defecto)
  python tools/graficar_anomalias.py --dias 0         # todo el historial descargado
  python tools/graficar_anomalias.py --ultimas 5 --out signals/grafico_anomalias.html
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import json
import math
import re
import sys
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DETECTOR_DIR = PROJECT_ROOT / "detector"
DEFAULT_CSV = PROJECT_ROOT / "signals" / "signals.csv"
DEFAULT_OUT = PROJECT_ROOT / "signals" / "grafico_anomalias.html"

if str(DETECTOR_DIR) not in sys.path:
    sys.path.insert(0, str(DETECTOR_DIR))

import anomaly_detector as ad  # noqa: E402

REQUIRED_COLUMNS = {
    "utc_epoch",
    "et_iso",
    "sp_return",
    "sp_z",
    "nq_return",
    "nq_z",
    "sp_upper",
    "sp_lower",
    "nq_upper",
    "nq_lower",
    "signal",
}

POSITIVE_TEXT = "ANOMALIA POSITIVA SIMULTANEA"
NEGATIVE_TEXT = "ANOMALIA NEGATIVA SIMULTANEA"
EXT_SUFFIX = " (EXTENDIDA)"
WIDE_SUFFIX = " (AMPLIADA)"
STRONG_SUFFIX = " (FUERTE)"
BRAND = "seventeen"

# Geometria del SVG
WIDTH = 1280
LEFT = 80
RIGHT = 30
TOP = 98
PANEL_HEIGHT = 390
PLOT_HEIGHT = 348
GAP = 58
BOTTOM = 24

COLOR_RETURN = "#555555"
COLOR_UPPER = "#d62728"
COLOR_LOWER = "#2ca02c"
COLOR_POSITIVE = "#00e000"
COLOR_NEGATIVE = "#ff2a2a"
COLOR_AXIS = "#777777"
COLOR_TEXT = "#444444"
COLOR_GRID = "#ececec"


class ChartError(Exception):
    """Error controlado de la grafica (datos o escritura)."""


# --------------------------------------------------------------------------- #
# Datos
# --------------------------------------------------------------------------- #

def _opt_float(raw: dict, key: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def load_signals(csv_path: Path) -> tuple[list[dict], float]:
    """Lee signals.csv y devuelve (filas, umbral_sigma)."""
    try:
        text = csv_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ChartError(
            f"No se pudo leer {csv_path}: {exc}. Ejecuta primero: python detector/anomaly_detector.py"
        ) from exc

    lines = [ln for ln in text.splitlines() if ln.strip()]
    threshold = 3.0
    if lines and lines[0].startswith("#"):
        match = re.search(r"threshold=([0-9.]+)", lines[0])
        if match:
            try:
                threshold = float(match.group(1))
            except ValueError:
                pass
        lines = lines[1:]
    if len(lines) < 2:
        raise ChartError(f"{csv_path} no tiene datos. Ejecuta primero: python detector/anomaly_detector.py")

    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    header = set(reader.fieldnames or [])
    missing = sorted(REQUIRED_COLUMNS - header)
    if missing:
        raise ChartError(
            "A signals.csv le faltan columnas: " + ", ".join(missing)
            + ". Vuelve a ejecutar: python detector/anomaly_detector.py"
        )

    rows: list[dict] = []
    for raw in reader:
        try:
            rows.append(
                {
                    "epoch": int(raw["utc_epoch"]),
                    "et": (raw["et_iso"] or "").strip(),
                    "sp_return": float(raw["sp_return"]),
                    "sp_z": float(raw["sp_z"]),
                    "sp_upper": float(raw["sp_upper"]),
                    "sp_lower": float(raw["sp_lower"]),
                    "nq_return": float(raw["nq_return"]),
                    "nq_z": float(raw["nq_z"]),
                    "nq_upper": float(raw["nq_upper"]),
                    "nq_lower": float(raw["nq_lower"]),
                    "signal": int(raw["signal"]),
                    "ext_signal": int(raw.get("ext_signal") or 0),
                    "wide_signal": int(raw.get("wide_signal") or 0),
                    "strong_signal": int(raw.get("strong_signal") or 0),
                    "sp_rz": _opt_float(raw, "sp_rz"),
                    "nq_rz": _opt_float(raw, "nq_rz"),
                    "sp_range_ratio": _opt_float(raw, "sp_range_ratio"),
                    "nq_range_ratio": _opt_float(raw, "nq_range_ratio"),
                }
            )
        except (TypeError, ValueError, KeyError) as exc:
            raise ChartError(f"Fila no valida en {csv_path}: {exc}") from exc

    if not rows:
        raise ChartError(f"{csv_path} no tiene velas. Ejecuta primero: python detector/anomaly_detector.py")
    rows.sort(key=lambda r: r["epoch"])
    return rows, threshold


def filter_last_days(rows: list[dict], days: int) -> list[dict]:
    """Filas de los ultimos `days` dias (0 = todas)."""
    if days <= 0 or not rows:
        return rows
    cutoff = rows[-1]["epoch"] - days * 86400
    selected = [r for r in rows if r["epoch"] >= cutoff]
    return selected if selected else rows[-1:]


def signal_of(row: dict) -> tuple[int, str]:
    """Devuelve (valor, tipo) de la senal de una fila: CORE, EXT, WIDE, STRONG o cadena vacia."""
    if row.get("signal", 0) != 0:
        return row["signal"], "CORE"
    if row.get("ext_signal", 0) != 0:
        return row["ext_signal"], "EXT"
    if row.get("wide_signal", 0) != 0:
        return row["wide_signal"], "WIDE"
    if row.get("strong_signal", 0) != 0:
        return row["strong_signal"], "STRONG"
    return 0, ""


# --------------------------------------------------------------------------- #
# Utilidades de ejes
# --------------------------------------------------------------------------- #

def _nice_step(span: float, target_ticks: int = 6) -> float:
    if span <= 0:
        return 0.001
    raw = span / max(1, target_ticks - 1)
    magnitude = 10 ** math.floor(math.log10(raw))
    for factor in (1.0, 2.0, 2.5, 5.0, 10.0):
        if factor * magnitude >= raw:
            return factor * magnitude
    return 10.0 * magnitude


def _decimals_for(step: float) -> int:
    if step <= 0:
        return 3
    exponent = math.floor(math.log10(step))
    scaled = step / (10 ** exponent)
    decimals = max(0, -exponent)
    if abs(scaled - round(scaled)) > 1e-9:
        decimals += 1
    return decimals


def y_ticks(lo: float, hi: float) -> tuple[list[float], int]:
    """Ticks 'bonitos' para el eje Y (incluye siempre el 0)."""
    lo = min(lo, 0.0)
    hi = max(hi, 0.0)
    span = hi - lo
    pad = span * 0.07 if span > 0 else 0.001
    lo -= pad
    hi += pad
    step = _nice_step(hi - lo)
    decimals = _decimals_for(step)
    start = math.floor(lo / step) * step
    ticks: list[float] = []
    value = start
    while value <= hi + step * 0.5:
        rounded = round(value, decimals + 3)
        if abs(rounded) < step * 1e-6:
            rounded = 0.0
        ticks.append(rounded)
        value += step
    return ticks, decimals


def format_tick(value: float, decimals: int) -> str:
    if abs(value) < 1e-12:
        value = 0.0
    return f"{value:.{decimals}f}"


def x_tick_epochs(rows: list[dict], target: int = 6) -> list[int]:
    first = rows[0]["epoch"]
    last = rows[-1]["epoch"]
    if last <= first:
        return [first]
    result = []
    for i in range(target):
        epoch = round(first + (last - first) * i / (target - 1))
        result.append(int(epoch))
    return result


# --------------------------------------------------------------------------- #
# SVG estatico (vista inicial; el navegador lo sustituye por la version interactiva)
# --------------------------------------------------------------------------- #

def _fmt(value: float) -> str:
    return f"{value:.2f}"


def _polyline_points(rows: list[dict], key: str, x_px, y_px) -> str:
    parts = []
    for row in rows:
        value = row.get(key)
        if value is None or not math.isfinite(value):
            continue
        parts.append(f"{_fmt(x_px(row['epoch']))},{_fmt(y_px(value))}")
    return " ".join(parts)


def _triangle(x: float, y: float, up: bool, color: str, hollow: bool = False) -> str:
    if up:
        points = f"{x:.2f},{y - 11:.2f} {x - 6.2:.2f},{y - 1:.2f} {x + 6.2:.2f},{y - 1:.2f}"
    else:
        points = f"{x:.2f},{y + 11:.2f} {x - 6.2:.2f},{y + 1:.2f} {x + 6.2:.2f},{y + 1:.2f}"
    if hollow:
        return f'<polygon points="{points}" fill="#ffffff" stroke="{color}" stroke-width="1.8"/>'
    return f'<polygon points="{points}" fill="{color}" stroke="#ffffff" stroke-width="0.6"/>'


def _diamond(x: float, y: float, color: str) -> str:
    r = 5.2
    points = f"{x:.2f},{y - r:.2f} {x + r:.2f},{y:.2f} {x:.2f},{y + r:.2f} {x - r:.2f},{y:.2f}"
    return f'<polygon points="{points}" fill="#ffffff" stroke="{color}" stroke-width="1.8"/>'


def _square(x: float, y: float, color: str) -> str:
    r = 4.2
    return (
        f'<rect x="{x - r:.2f}" y="{y - r:.2f}" width="{r * 2:.2f}" height="{r * 2:.2f}" '
        f'fill="#ffffff" stroke="{color}" stroke-width="1.8"/>'
    )


def _panel_svg(
    rows: list[dict],
    top: float,
    title: str,
    return_label: str,
    return_key: str,
    upper_key: str,
    lower_key: str,
    threshold: float,
) -> str:
    px0 = LEFT
    px1 = WIDTH - RIGHT
    py0 = top
    py1 = top + PLOT_HEIGHT

    values: list[float] = []
    for row in rows:
        values.extend(
            [row[return_key], row[upper_key], row[lower_key]]
        )
    lo = min(values)
    hi = max(values)
    ticks, decimals = y_ticks(lo, hi)
    y_lo = min(ticks[0], lo)
    y_hi = max(ticks[-1], hi)

    first_epoch = rows[0]["epoch"]
    last_epoch = rows[-1]["epoch"]
    span_epoch = max(1, last_epoch - first_epoch)

    def x_px(epoch: int) -> float:
        return px0 + (epoch - first_epoch) / span_epoch * (px1 - px0)

    def y_px(value: float) -> float:
        return py1 - (value - y_lo) / (y_hi - y_lo) * (py1 - py0)

    out: list[str] = []
    # subtitulo del panel
    out.append(
        f'<text x="{(px0 + px1) / 2:.1f}" y="{top - 10:.1f}" text-anchor="middle" '
        f'font-size="11" fill="#666666">{html.escape(title)}</text>'
    )

    # rejilla horizontal y eje Y
    for tick in ticks:
        y = y_px(tick)
        out.append(
            f'<line x1="{px0}" y1="{y:.2f}" x2="{px1}" y2="{y:.2f}" '
            f'stroke="{COLOR_GRID}" stroke-width="1"/>'
        )
        out.append(
            f'<line x1="{px0 - 4}" y1="{y:.2f}" x2="{px0}" y2="{y:.2f}" '
            f'stroke="{COLOR_AXIS}" stroke-width="1"/>'
        )
        out.append(
            f'<text x="{px0 - 8}" y="{y + 3.5:.2f}" text-anchor="end" '
            f'font-size="10" fill="{COLOR_TEXT}">{format_tick(tick, decimals)}</text>'
        )

    # eje X con fechas en hora ET
    for epoch in x_tick_epochs(rows):
        x = x_px(epoch)
        label = ad.to_eastern(epoch).strftime("%Y-%m-%d")
        out.append(
            f'<line x1="{x:.2f}" y1="{py1}" x2="{x:.2f}" y2="{py1 + 4}" '
            f'stroke="{COLOR_AXIS}" stroke-width="1"/>'
        )
        out.append(
            f'<text x="{x:.2f}" y="{py1 + 18}" text-anchor="middle" '
            f'font-size="10" fill="{COLOR_TEXT}">{label}</text>'
        )

    # etiqueta eje Y
    out.append(
        f'<text x="22" y="{(py0 + py1) / 2:.1f}" font-size="11" fill="{COLOR_TEXT}" '
        f'text-anchor="middle" transform="rotate(-90 22 {(py0 + py1) / 2:.1f})">Log Return</text>'
    )

    # marco del panel
    out.append(
        f'<rect x="{px0}" y="{py0}" width="{px1 - px0}" height="{py1 - py0}" '
        f'fill="none" stroke="{COLOR_AXIS}" stroke-width="1.2"/>'
    )

    # series: canal +-3 sigma y retorno logaritmico
    out.append(
        f'<polyline points="{_polyline_points(rows, upper_key, x_px, y_px)}" fill="none" '
        f'stroke="{COLOR_UPPER}" stroke-width="1.5" stroke-dasharray="6,4" '
        f'stroke-linejoin="round" clip-path="url(#clip-{int(top)})"/>'
    )
    out.append(
        f'<polyline points="{_polyline_points(rows, lower_key, x_px, y_px)}" fill="none" '
        f'stroke="{COLOR_LOWER}" stroke-width="1.5" stroke-dasharray="6,4" '
        f'stroke-linejoin="round" clip-path="url(#clip-{int(top)})"/>'
    )
    out.append(
        f'<polyline points="{_polyline_points(rows, return_key, x_px, y_px)}" fill="none" '
        f'stroke="{COLOR_RETURN}" stroke-width="1.0" clip-path="url(#clip-{int(top)})"/>'
    )

    # marcadores: triangulo lleno = base; hueco = extendida; rombo = ampliada; cuadrado = fuerte
    for row in rows:
        signal, tier = signal_of(row)
        if signal == 0:
            continue
        x = x_px(row["epoch"])
        y = y_px(row[return_key])
        color = COLOR_POSITIVE if signal > 0 else COLOR_NEGATIVE
        if tier == "WIDE":
            out.append(_diamond(x, max(py0 + 8.0, min(py1 - 8.0, y)), color))
        elif tier == "STRONG":
            out.append(_square(x, max(py0 + 8.0, min(py1 - 8.0, y)), color))
        elif tier == "EXT":
            if signal > 0:
                out.append(_triangle(x, max(py0 + 12.0, min(py1 - 2.0, y)), True, color, True))
            else:
                out.append(_triangle(x, max(py0 + 2.0, min(py1 - 12.0, y)), False, color, True))
        else:
            if signal > 0:
                out.append(_triangle(x, max(py0 + 12.0, min(py1 - 2.0, y)), True, color, False))
            else:
                out.append(_triangle(x, max(py0 + 2.0, min(py1 - 12.0, y)), False, color, False))

    # leyenda arriba a la izquierda (como en el video)
    lx = px0 + 14
    ly = py0 + 12
    legend_rows = [
        ("line", COLOR_RETURN, return_label),
        ("dash", COLOR_UPPER, f"+{threshold:g} Sigma"),
        ("dash", COLOR_LOWER, f"-{threshold:g} Sigma"),
        ("tri_up", COLOR_POSITIVE, "Señal positiva"),
        ("tri_down", COLOR_NEGATIVE, "Señal negativa"),
        ("tri_up_ext", COLOR_POSITIVE, "Señal extendida"),
        ("diamond", COLOR_POSITIVE, "Señal ampliada"),
        ("square", COLOR_POSITIVE, "Señal fuerte"),
    ]
    row_height = 18
    box_width = 178
    box_height = row_height * len(legend_rows) + 12
    out.append(
        f'<rect x="{lx}" y="{ly}" width="{box_width}" height="{box_height}" '
        f'fill="#ffffff" fill-opacity="0.88" stroke="#cccccc" stroke-width="0.8"/>'
    )
    cy = ly + 6 + row_height / 2
    for kind, color, text in legend_rows:
        if kind == "line":
            out.append(
                f'<line x1="{lx + 8}" y1="{cy:.1f}" x2="{lx + 34}" y2="{cy:.1f}" '
                f'stroke="{color}" stroke-width="1.2"/>'
            )
        elif kind == "dash":
            out.append(
                f'<line x1="{lx + 8}" y1="{cy:.1f}" x2="{lx + 34}" y2="{cy:.1f}" '
                f'stroke="{color}" stroke-width="1.5" stroke-dasharray="5,3"/>'
            )
        elif kind == "tri_up_ext":
            out.append(
                f'<polygon points="{lx + 21:.1f},{cy - 5:.1f} {lx + 15:.1f},{cy + 4:.1f} '
                f'{lx + 27:.1f},{cy + 4:.1f}" fill="#ffffff" stroke="{color}" stroke-width="1.6"/>'
            )
        elif kind == "diamond":
            out.append(
                f'<polygon points="{lx + 21:.1f},{cy - 4.5:.1f} {lx + 25.5:.1f},{cy:.1f} '
                f'{lx + 21:.1f},{cy + 4.5:.1f} {lx + 16.5:.1f},{cy:.1f}" '
                f'fill="#ffffff" stroke="{color}" stroke-width="1.6"/>'
            )
        elif kind == "square":
            out.append(
                f'<rect x="{lx + 17:.1f}" y="{cy - 4:.1f}" width="8" height="8" '
                f'fill="#ffffff" stroke="{color}" stroke-width="1.6"/>'
            )
        elif kind == "tri_up":
            out.append(
                f'<polygon points="{lx + 21:.1f},{cy - 5:.1f} {lx + 15:.1f},{cy + 4:.1f} '
                f'{lx + 27:.1f},{cy + 4:.1f}" fill="{color}"/>'
            )
        else:
            out.append(
                f'<polygon points="{lx + 21:.1f},{cy + 5:.1f} {lx + 15:.1f},{cy - 4:.1f} '
                f'{lx + 27:.1f},{cy - 4:.1f}" fill="{color}"/>'
            )
        out.append(
            f'<text x="{lx + 40}" y="{cy + 3.5:.1f}" font-size="11" '
            f'fill="{COLOR_TEXT}">{html.escape(text)}</text>'
        )
        cy += row_height

    # zona de recorte para que las lineas no salgan del panel
    clip_id = f"clip-{int(top)}"
    out.insert(
        0,
        f'<clipPath id="{clip_id}"><rect x="{px0}" y="{py0}" width="{px1 - px0}" '
        f'height="{py1 - py0}"/></clipPath>',
    )
    return "\n".join(out)


def build_svg(rows: list[dict], threshold: float = 3.0) -> str:
    """SVG completo con los dos paneles (S&P 500 arriba, Nasdaq 100 abajo)."""
    height = TOP + PANEL_HEIGHT + GAP + PANEL_HEIGHT + BOTTOM
    top1 = TOP
    top2 = TOP + PANEL_HEIGHT + GAP

    panels = [
        _panel_svg(
            rows, top1, "MES (S&P 500) - Anomalias estadisticas", "SP Log Return",
            "sp_return", "sp_upper", "sp_lower", threshold,
        ),
        _panel_svg(
            rows, top2, "MNQ (Nasdaq 100) - Anomalias estadisticas", "NQ Log Return",
            "nq_return", "nq_upper", "nq_lower", threshold,
        ),
    ]

    return (
        f'<svg id="chart-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img" '
        f'aria-label="Anomalias simultaneas S&P 500 / Nasdaq 100">\n'
        f'<rect x="0" y="0" width="{WIDTH}" height="{height}" fill="#ffffff"/>\n'
        f'<text x="{WIDTH / 2:.1f}" y="38" text-anchor="middle" font-size="19" '
        f'font-weight="600" letter-spacing="2" fill="#333333">'
        'ANOMALIAS SIMULTANEAS MES / MNQ (S&amp;P 500 / NASDAQ 100)</text>\n'
        f'<text x="{WIDTH - RIGHT}" y="{height - 8}" text-anchor="end" '
        f'font-family="Arial, Helvetica, sans-serif" font-size="9" fill="#999999">{BRAND}</text>\n'
        + "\n".join(panels)
        + "\n</svg>"
    )


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #

def render_signals_text(rows: list[dict], last: int = 8) -> str:
    """Lista de ultimas senales con el mismo formato que imprime el video."""
    signals = [r for r in rows if signal_of(r)[0] != 0]
    if last > 0:
        signals = signals[-last:]
    blocks: list[str] = []
    separator = "-" * 72
    for row in signals:
        value, tier = signal_of(row)
        kind = POSITIVE_TEXT if value > 0 else NEGATIVE_TEXT
        if tier == "EXT":
            kind += EXT_SUFFIX
        elif tier == "WIDE":
            kind += WIDE_SUFFIX
        elif tier == "STRONG":
            kind += STRONG_SUFFIX
        et_time = row["et"] + ":00" if len(row["et"]) == 16 else row["et"]
        blocks.append(
            f"{et_time} | {kind}\n"
            f"SP Return: {row['sp_return']:.6f} | SP Z: {row['sp_z']:.2f}\n"
            f"NQ Return: {row['nq_return']:.6f} | NQ Z: {row['nq_z']:.2f}\n"
            f"{separator}"
        )
    if not blocks:
        return "No hay senales simultaneas en los datos descargados."
    return "\n".join(blocks)


def chart_payload(rows: list[dict], threshold: float) -> dict:
    """Datos compactos para el render interactivo en el navegador."""
    if not rows:
        rows = [{
            "epoch": 0, "et": "", "sp_return": 0.0, "sp_z": 0.0, "sp_upper": 0.0, "sp_lower": 0.0,
            "nq_return": 0.0, "nq_z": 0.0, "nq_upper": 0.0, "nq_lower": 0.0,
            "signal": 0, "ext_signal": 0, "wide_signal": 0, "strong_signal": 0,
        }]

    def axis(lo_keys: tuple[str, str, str]) -> tuple[list[float], int]:
        values: list[float] = []
        for row in rows:
            for key in lo_keys:
                value = row.get(key)
                if value is not None:
                    values.append(value)
        lo = min(values)
        hi = max(values)
        ticks, decimals = y_ticks(lo, hi)
        return [min(ticks[0], lo), max(ticks[-1], hi), ticks, decimals], decimals

    sp_axis, sp_dec = axis(("sp_return", "sp_upper", "sp_lower"))
    nq_axis, nq_dec = axis(("nq_return", "nq_upper", "nq_lower"))
    height = TOP + PANEL_HEIGHT + GAP + PANEL_HEIGHT + BOTTOM
    panel_rows = []
    for row in rows:
        panel_rows.append([
            row["epoch"],
            round(row["sp_return"], 6),
            round(row["sp_z"], 3),
            round(row["sp_upper"], 6),
            round(row["sp_lower"], 6),
            round(row["nq_return"], 6),
            round(row["nq_z"], 3),
            round(row["nq_upper"], 6),
            round(row["nq_lower"], 6),
            int(row.get("signal", 0)),
            int(row.get("ext_signal", 0)),
            int(row.get("wide_signal", 0)),
            None if row.get("sp_rz") is None else round(row["sp_rz"], 3),
            None if row.get("nq_rz") is None else round(row["nq_rz"], 3),
            None if row.get("sp_range_ratio") is None else round(row["sp_range_ratio"], 3),
            None if row.get("nq_range_ratio") is None else round(row["nq_range_ratio"], 3),
            row.get("et", ""),
            int(row.get("strong_signal", 0)),
        ])
    return {
        "width": WIDTH,
        "height": height,
        "left": LEFT,
        "right": RIGHT,
        "top": TOP,
        "panelHeight": PANEL_HEIGHT,
        "plotHeight": PLOT_HEIGHT,
        "gap": GAP,
        "bottom": BOTTOM,
        "threshold": threshold,
        "brand": BRAND,
        "panels": [
            {
                "title": "MES (S&P 500) - Anomalias estadisticas",
                "returnLabel": "SP Log Return",
                "top": TOP,
                "yLo": sp_axis[0],
                "yHi": sp_axis[1],
                "ticks": sp_axis[2],
                "decimals": sp_dec,
            },
            {
                "title": "MNQ (Nasdaq 100) - Anomalias estadisticas",
                "returnLabel": "NQ Log Return",
                "top": TOP + PANEL_HEIGHT + GAP,
                "yLo": nq_axis[0],
                "yHi": nq_axis[1],
                "ticks": nq_axis[2],
                "decimals": nq_dec,
            },
        ],
        "rows": panel_rows,
    }


_INTERACTIVE_SCRIPT = r"""
(function () {
  const DATA = JSON.parse(document.getElementById("chart-data").textContent);
  const wrap = document.getElementById("chart-wrap");
  const svg = document.getElementById("chart-svg") || wrap.querySelector("svg");
  const tooltip = document.getElementById("tooltip");
  const rangeLabel = document.getElementById("range-label");
  const ROWS = DATA.rows;
  const W = DATA.width, H = DATA.height;
  const PX0 = DATA.left, PX1 = W - DATA.right;
  const COLORS = {
    ret: "#555555", up: "#d62728", low: "#2ca02c",
    pos: "#00e000", neg: "#ff2a2a", axis: "#777777",
    text: "#444444", grid: "#ececec"
  };
  const fmt = (v, d) => (Math.abs(v) < 1e-12 ? 0 : v).toFixed(d);
  const firstEpoch = ROWS[0][0], lastEpoch = ROWS[ROWS.length - 1][0];
  const fullSpan = Math.max(1, lastEpoch - firstEpoch);
  const minSpan = Math.max(300 * 4, Math.min(fullSpan, 300 * 8));
  const state = { x0: firstEpoch, x1: lastEpoch, drag: null };

  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  function xOf(epoch) {
    return PX0 + (epoch - state.x0) / Math.max(1, state.x1 - state.x0) * (PX1 - PX0);
  }
  function yOf(value, panel) {
    const py0 = panel.top, py1 = panel.top + DATA.plotHeight;
    return py1 - (value - panel.yLo) / (panel.yHi - panel.yLo) * (py1 - py0);
  }
  function tickDate(epoch) {
    const d = new Date(epoch * 1000);
    // Fecha en hora del Este de EE. UU. (ET)
    try {
      return new Intl.DateTimeFormat("en-CA", {
        timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit"
      }).format(d);
    } catch (e) {
      return d.toISOString().slice(0, 10);
    }
  }
  function tickTime(epoch) {
    const d = new Date(epoch * 1000);
    try {
      return new Intl.DateTimeFormat("en-GB", {
        timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false
      }).format(d);
    } catch (e) {
      return "";
    }
  }
  function visibleRows() {
    const span = state.x1 - state.x0;
    const lo = state.x0 - span * 0.03, hi = state.x1 + span * 0.03;
    return ROWS.filter(r => r[0] >= lo && r[0] <= hi);
  }
  function polyline(rows, idx, panel) {
    const parts = [];
    for (const r of rows) {
      if (r[idx] === null || r[idx] === undefined) continue;
      parts.push(xOf(r[0]).toFixed(2) + "," + yOf(r[idx], panel).toFixed(2));
    }
    return parts.join(" ");
  }
  function triangle(x, y, up, color, hollow) {
    const pts = up
      ? `${x.toFixed(2)},${(y - 11).toFixed(2)} ${(x - 6.2).toFixed(2)},${(y - 1).toFixed(2)} ${(x + 6.2).toFixed(2)},${(y - 1).toFixed(2)}`
      : `${x.toFixed(2)},${(y + 11).toFixed(2)} ${(x - 6.2).toFixed(2)},${(y + 1).toFixed(2)} ${(x + 6.2).toFixed(2)},${(y + 1).toFixed(2)}`;
    return hollow
      ? `<polygon points="${pts}" fill="#ffffff" stroke="${color}" stroke-width="1.8"/>`
      : `<polygon points="${pts}" fill="${color}" stroke="#ffffff" stroke-width="0.6"/>`;
  }
  function diamond(x, y, color) {
    const r = 5.2;
    const pts = `${x.toFixed(2)},${(y - r).toFixed(2)} ${(x + r).toFixed(2)},${y.toFixed(2)} ${x.toFixed(2)},${(y + r).toFixed(2)} ${(x - r).toFixed(2)},${y.toFixed(2)}`;
    return `<polygon points="${pts}" fill="#ffffff" stroke="${color}" stroke-width="1.8"/>`;
  }
  function square(x, y, color) {
    const r = 4.2;
    return `<rect x="${(x - r).toFixed(2)}" y="${(y - r).toFixed(2)}" width="${(r * 2).toFixed(2)}" height="${(r * 2).toFixed(2)}" fill="#ffffff" stroke="${color}" stroke-width="1.8"/>`;
  }
  function legend(panel, retIdx) {
    const lx = PX0 + 14, ly = panel.top + 12, rh = 18;
    const items = [
      ["line", COLORS.ret, panel.returnLabel],
      ["dash", COLORS.up, "+" + Number(DATA.threshold) + " Sigma"],
      ["dash", COLORS.low, "-" + Number(DATA.threshold) + " Sigma"],
      ["tri_up", COLORS.pos, "Señal positiva"],
      ["tri_down", COLORS.neg, "Señal negativa"],
      ["tri_up_ext", COLORS.pos, "Señal extendida"],
      ["diamond", COLORS.pos, "Señal ampliada"],
      ["square", COLORS.pos, "Señal fuerte"],
    ];
    const bh = rh * items.length + 12;
    let s = `<rect x="${lx}" y="${ly}" width="178" height="${bh}" fill="#ffffff" fill-opacity="0.88" stroke="#cccccc" stroke-width="0.8"/>`;
    let cy = ly + 6 + rh / 2;
    for (const [kind, color, text] of items) {
      if (kind === "line") s += `<line x1="${lx + 8}" y1="${cy}" x2="${lx + 34}" y2="${cy}" stroke="${color}" stroke-width="1.2"/>`;
      else if (kind === "dash") s += `<line x1="${lx + 8}" y1="${cy}" x2="${lx + 34}" y2="${cy}" stroke="${color}" stroke-width="1.5" stroke-dasharray="5,3"/>`;
      else if (kind === "tri_up_ext") s += `<polygon points="${lx + 21},${cy - 5} ${lx + 15},${cy + 4} ${lx + 27},${cy + 4}" fill="#ffffff" stroke="${color}" stroke-width="1.6"/>`;
      else if (kind === "diamond") s += `<polygon points="${lx + 21},${cy - 4.5} ${lx + 25.5},${cy} ${lx + 21},${cy + 4.5} ${lx + 16.5},${cy}" fill="#ffffff" stroke="${color}" stroke-width="1.6"/>`;
      else if (kind === "square") s += `<rect x="${lx + 17}" y="${cy - 4}" width="8" height="8" fill="#ffffff" stroke="${color}" stroke-width="1.6"/>`;
      else if (kind === "tri_up") s += `<polygon points="${lx + 21},${cy - 5} ${lx + 15},${cy + 4} ${lx + 27},${cy + 4}" fill="${color}"/>`;
      else s += `<polygon points="${lx + 21},${cy + 5} ${lx + 15},${cy - 4} ${lx + 27},${cy - 4}" fill="${color}"/>`;
      s += `<text x="${lx + 40}" y="${cy + 3.5}" font-size="11" fill="${COLORS.text}">${esc(text)}</text>`;
      cy += rh;
    }
    return s;
  }
  function panelSvg(panel, index) {
    const retIdx = index === 0 ? 1 : 5;
    const upIdx = index === 0 ? 3 : 7;
    const loIdx = index === 0 ? 4 : 8;
    const py0 = panel.top, py1 = panel.top + DATA.plotHeight;
    const visible = visibleRows();
    const clipId = "clip-" + index;
    let s = `<clipPath id="${clipId}"><rect x="${PX0}" y="${py0}" width="${PX1 - PX0}" height="${py1 - py0}"/></clipPath>`;
    s += `<text x="${(PX0 + PX1) / 2}" y="${panel.top - 10}" text-anchor="middle" font-size="11" fill="#666666">${esc(panel.title)}</text>`;
    for (const tick of panel.ticks) {
      const y = yOf(tick, panel);
      s += `<line x1="${PX0}" y1="${y.toFixed(2)}" x2="${PX1}" y2="${y.toFixed(2)}" stroke="${COLORS.grid}" stroke-width="1"/>`;
      s += `<line x1="${PX0 - 4}" y1="${y.toFixed(2)}" x2="${PX0}" y2="${y.toFixed(2)}" stroke="${COLORS.axis}" stroke-width="1"/>`;
      s += `<text x="${PX0 - 8}" y="${(y + 3.5).toFixed(2)}" text-anchor="end" font-size="10" fill="${COLORS.text}">${fmt(tick, panel.decimals)}</text>`;
    }
    const ticksX = 6;
    for (let i = 0; i < ticksX; i++) {
      const epoch = Math.round(state.x0 + (state.x1 - state.x0) * i / (ticksX - 1));
      const x = xOf(epoch);
      s += `<line x1="${x.toFixed(2)}" y1="${py1}" x2="${x.toFixed(2)}" y2="${py1 + 4}" stroke="${COLORS.axis}" stroke-width="1"/>`;
      const label = state.x1 - state.x0 > 86400 * 1.5 ? tickDate(epoch) : (tickDate(epoch) + " " + tickTime(epoch));
      s += `<text x="${x.toFixed(2)}" y="${py1 + 18}" text-anchor="middle" font-size="10" fill="${COLORS.text}">${label}</text>`;
    }
    s += `<text x="22" y="${(py0 + py1) / 2}" font-size="11" fill="${COLORS.text}" text-anchor="middle" transform="rotate(-90 22 ${(py0 + py1) / 2})">Log Return</text>`;
    s += `<rect x="${PX0}" y="${py0}" width="${PX1 - PX0}" height="${py1 - py0}" fill="none" stroke="${COLORS.axis}" stroke-width="1.2"/>`;
    s += `<polyline points="${polyline(visible, upIdx, panel)}" fill="none" stroke="${COLORS.up}" stroke-width="1.5" stroke-dasharray="6,4" stroke-linejoin="round" clip-path="url(#${clipId})"/>`;
    s += `<polyline points="${polyline(visible, loIdx, panel)}" fill="none" stroke="${COLORS.low}" stroke-width="1.5" stroke-dasharray="6,4" stroke-linejoin="round" clip-path="url(#${clipId})"/>`;
    s += `<polyline points="${polyline(visible, retIdx, panel)}" fill="none" stroke="${COLORS.ret}" stroke-width="1.0" clip-path="url(#${clipId})"/>`;
    for (const r of visible) {
      let value = r[9], tier = "CORE";
      if (!value && r[10]) { value = r[10]; tier = "EXT"; }
      if (!value && r[11]) { value = r[11]; tier = "WIDE"; }
      if (!value && r[17]) { value = r[17]; tier = "STRONG"; }
      if (!value) continue;
      const x = xOf(r[0]);
      if (x < PX0 - 2 || x > PX1 + 2) continue;
      const yRaw = yOf(r[retIdx], panel);
      const color = value > 0 ? COLORS.pos : COLORS.neg;
      if (tier === "WIDE") {
        s += diamond(x, Math.max(py0 + 8, Math.min(py1 - 8, yRaw)), color);
      } else if (tier === "STRONG") {
        s += square(x, Math.max(py0 + 8, Math.min(py1 - 8, yRaw)), color);
      } else if (tier === "EXT") {
        s += value > 0
          ? triangle(x, Math.max(py0 + 12, Math.min(py1 - 2, yRaw)), true, color, true)
          : triangle(x, Math.max(py0 + 2, Math.min(py1 - 12, yRaw)), false, color, true);
      } else {
        s += value > 0
          ? triangle(x, Math.max(py0 + 12, Math.min(py1 - 2, yRaw)), true, color, false)
          : triangle(x, Math.max(py0 + 2, Math.min(py1 - 12, yRaw)), false, color, false);
      }
    }
    s += legend(panel, retIdx);
    return s;
  }
  function render() {
    let s = `<rect x="0" y="0" width="${W}" height="${H}" fill="#ffffff"/>`;
    s += `<text x="${W / 2}" y="38" text-anchor="middle" font-size="19" font-weight="600" letter-spacing="2" fill="#333333">ANOMALIAS SIMULTANEAS MES / MNQ (S&amp;P 500 / NASDAQ 100)</text>`;
    s += panelSvg(DATA.panels[0], 0) + panelSvg(DATA.panels[1], 1);
    s += `<text x="${W - DATA.right}" y="${H - 8}" text-anchor="end" font-family="Arial, Helvetica, sans-serif" font-size="9" fill="#999999">${esc(DATA.brand)}</text>`;
    s += `<g id="crosshair" style="display:none;pointer-events:none"></g>`;
    svg.innerHTML = s;
    const spanDays = ((state.x1 - state.x0) / 86400);
    rangeLabel.textContent = "Mostrando " + tickDate(state.x0) + " " + tickTime(state.x0) + " a " +
      tickDate(state.x1) + " " + tickTime(state.x1) + " ET (" + spanDays.toFixed(1) + " dias)";
  }
  function nearestRow(epoch) {
    let lo = 0, hi = ROWS.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (ROWS[mid][0] < epoch) lo = mid + 1; else hi = mid;
    }
    if (lo > 0 && Math.abs(ROWS[lo - 1][0] - epoch) < Math.abs(ROWS[lo][0] - epoch)) lo--;
    return ROWS[lo];
  }
  function typeText(r) {
    let value = r[9], tier = "CORE";
    if (!value && r[10]) { value = r[10]; tier = "EXT"; }
    if (!value && r[11]) { value = r[11]; tier = "WIDE"; }
    if (!value && r[17]) { value = r[17]; tier = "STRONG"; }
    if (value) {
      let t = value > 0 ? "ANOMALIA POSITIVA SIMULTANEA" : "ANOMALIA NEGATIVA SIMULTANEA";
      if (tier === "EXT") t += " (EXTENDIDA)";
      if (tier === "WIDE") t += " (AMPLIADA)";
      if (tier === "STRONG") t += " (FUERTE)";
      return { text: t, color: value > 0 ? "#00c853" : "#ff5252" };
    }
    const zs = Math.abs(r[2]), zn = Math.abs(r[6]);
    if (zs >= Number(DATA.threshold) || zn >= Number(DATA.threshold)) {
      return { text: "Anomalia sin senal simultanea (un indice o signos opuestos)", color: "#b0bec5" };
    }
    return { text: "Sin senal", color: "#90a4ae" };
  }
  function pct(v) { return (v * 100).toFixed(2) + " %"; }
  function num(v, d) { return v === null || v === undefined ? "n/d" : Number(v).toFixed(d); }
  function updateCrosshair(event) {
    const box = svg.getBoundingClientRect();
    const x = (event.clientX - box.left) * W / box.width;
    const y = (event.clientY - box.top) * H / box.height;
    if (x < PX0 || x > PX1) { hideCrosshair(); return; }
    const epoch = state.x0 + (x - PX0) / (PX1 - PX0) * (state.x1 - state.x0);
    const r = nearestRow(epoch);
    const p0 = DATA.panels[0], p1 = DATA.panels[1];
    const cx = xOf(r[0]);
    const cy0 = yOf(r[1], p0), cy1 = yOf(r[5], p1);
    const g = document.getElementById("crosshair");
    if (!g) return;
    g.style.display = "";
    g.innerHTML =
      `<line x1="${cx}" y1="${p0.top}" x2="${cx}" y2="${p0.top + DATA.plotHeight}" stroke="#8899aa" stroke-width="1" stroke-dasharray="4,3"/>` +
      `<line x1="${cx}" y1="${p1.top}" x2="${cx}" y2="${p1.top + DATA.plotHeight}" stroke="#8899aa" stroke-width="1" stroke-dasharray="4,3"/>` +
      `<circle cx="${cx}" cy="${cy0}" r="4" fill="none" stroke="#333" stroke-width="1.2"/>` +
      `<circle cx="${cx}" cy="${cy1}" r="4" fill="none" stroke="#333" stroke-width="1.2"/>`;
    const type = typeText(r);
    tooltip.style.display = "block";
    tooltip.innerHTML =
      `<div class="tt-time">${esc(r[16])} ET</div>` +
      `<div class="tt-kind" style="color:${type.color}">${esc(type.text)}</div>` +
      `<div><b>SP</b> ret ${pct(r[1])} | Z ${r[2].toFixed(2)} | Z robusta ${num(r[12], 2)} | rango ${num(r[14], 2)}x</div>` +
      `<div><b>NQ</b> ret ${pct(r[5])} | Z ${r[6].toFixed(2)} | Z robusta ${num(r[13], 2)} | rango ${num(r[15], 2)}x</div>`;
    const wrapBox = wrap.getBoundingClientRect();
    let tx = event.clientX - wrapBox.left + 16;
    let ty = event.clientY - wrapBox.top + 14;
    const tw = tooltip.offsetWidth || 300, th = tooltip.offsetHeight || 90;
    if (tx + tw > wrapBox.width - 8) tx = Math.max(8, event.clientX - wrapBox.left - tw - 16);
    if (ty + th > wrapBox.height - 8) ty = Math.max(8, event.clientY - wrapBox.top - th - 14);
    tooltip.style.left = tx + "px";
    tooltip.style.top = ty + "px";
  }
  function hideCrosshair() {
    const g = document.getElementById("crosshair");
    if (g) g.style.display = "none";
    tooltip.style.display = "none";
  }
  function zoomAt(factor, clientX) {
    const box = svg.getBoundingClientRect();
    const x = (clientX - box.left) * W / box.width;
    const ratio = Math.max(0, Math.min(1, (x - PX0) / (PX1 - PX0)));
    const anchor = state.x0 + ratio * (state.x1 - state.x0);
    let span = (state.x1 - state.x0) * factor;
    span = Math.max(minSpan, Math.min(fullSpan, span));
    let x0 = anchor - ratio * span;
    let x1 = x0 + span;
    if (x0 < firstEpoch) { x0 = firstEpoch; x1 = x0 + span; }
    if (x1 > lastEpoch) { x1 = lastEpoch; x0 = x1 - span; }
    if (x0 < firstEpoch) x0 = firstEpoch;
    state.x0 = x0; state.x1 = x1;
    hideCrosshair();
    render();
  }
  svg.addEventListener("wheel", function (e) {
    e.preventDefault();
    zoomAt(e.deltaY < 0 ? 0.8 : 1.25, e.clientX);
  }, { passive: false });
  svg.addEventListener("mousedown", function (e) {
    state.drag = { clientX: e.clientX, x0: state.x0, x1: state.x1 };
    hideCrosshair();
  });
  window.addEventListener("mousemove", function (e) {
    if (state.drag) {
      const box = svg.getBoundingClientRect();
      const dx = (e.clientX - state.drag.clientX) * W / box.width;
      const span = state.drag.x1 - state.drag.x0;
      const deltaEpoch = -dx / (PX1 - PX0) * span;
      let x0 = state.drag.x0 + deltaEpoch;
      let x1 = state.drag.x1 + deltaEpoch;
      if (x0 < firstEpoch) { x0 = firstEpoch; x1 = x0 + span; }
      if (x1 > lastEpoch) { x1 = lastEpoch; x0 = x1 - span; }
      state.x0 = x0; state.x1 = x1;
      render();
      return;
    }
    const box = svg.getBoundingClientRect();
    if (e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom) {
      updateCrosshair(e);
    } else {
      hideCrosshair();
    }
  });
  window.addEventListener("mouseup", function () { state.drag = null; });
  svg.addEventListener("dblclick", function () { reset(); });
  svg.addEventListener("mouseleave", hideCrosshair);
  function reset() {
    state.x0 = firstEpoch; state.x1 = lastEpoch;
    hideCrosshair();
    render();
  }
  document.getElementById("zoom-in").addEventListener("click", function () {
    const box = svg.getBoundingClientRect();
    zoomAt(0.8, box.left + box.width / 2);
  });
  document.getElementById("zoom-out").addEventListener("click", function () {
    const box = svg.getBoundingClientRect();
    zoomAt(1.25, box.left + box.width / 2);
  });
  document.getElementById("zoom-reset").addEventListener("click", reset);
  svg.setAttribute("viewBox", "0 0 " + W + " " + H);
  svg.setAttribute("width", W);
  svg.setAttribute("height", H);
  render();
})();
"""


def render_html(rows: list[dict], threshold: float = 3.0, last: int = 8, dias: int = 10) -> str:
    terminal = render_signals_text(rows, last)
    chart_rows = filter_last_days(rows, dias)
    svg = build_svg(chart_rows, threshold)
    payload = chart_payload(chart_rows, threshold)
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    data_json = data_json.replace("</", "<\\/")
    window_text = (
        f"Ultimos {dias} dias" if dias > 0 else "Todo el historial"
    )
    template = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Anomalias simultaneas S&P 500 / Nasdaq 100 (MNQ)</title>
<style>
  body { margin: 0; background: #f2f2f2; color: #333;
         font-family: "Segoe UI", Arial, Helvetica, sans-serif; }
  .wrap { max-width: 1320px; margin: 0 auto; padding: 16px; }
  .topbar { display: flex; align-items: center; justify-content: space-between;
            gap: 12px; margin-bottom: 8px; }
  .brand { font-family: Arial, Helvetica, sans-serif; font-size: 7pt; letter-spacing: 1px;
           color: #6b7a90; text-transform: lowercase; }
  .controls { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .controls button { font: 12px Arial, Helvetica, sans-serif; padding: 4px 10px;
                     border: 1px solid #c3ccd8; background: #fff; color: #333;
                     border-radius: 3px; cursor: pointer; }
  .controls button:hover { background: #eef3f9; }
  .range { font-size: 11px; color: #6b7a90; margin-left: 6px; }
  .terminal { background: #202020; color: #f2f2f2; padding: 14px 18px;
              font: 13px/1.45 Consolas, "Courier New", monospace; white-space: pre;
              overflow-x: auto; border-radius: 3px; }
  .chart { background: #ffffff; margin-top: 12px; padding: 12px 12px 6px;
           box-shadow: 0 1px 4px rgba(0, 0, 0, 0.18); position: relative; }
  .chart svg { display: block; width: 100%; height: auto; cursor: crosshair;
               user-select: none; touch-action: none; }
  .chart svg:active { cursor: grabbing; }
  #tooltip { position: absolute; display: none; z-index: 5; pointer-events: none;
             background: rgba(18, 24, 34, 0.94); color: #eef2f7; padding: 8px 10px;
             border-radius: 4px; font: 12px/1.5 Arial, Helvetica, sans-serif;
             box-shadow: 0 2px 8px rgba(0, 0, 0, 0.3); max-width: 420px; }
  #tooltip .tt-time { font-weight: 600; color: #ffffff; margin-bottom: 2px; }
  #tooltip .tt-kind { margin-bottom: 3px; font-size: 11px; letter-spacing: 0.3px; }
  .foot { color: #777; font-size: 11px; margin-top: 8px; }
</style>
</head>
<body>
<div class="wrap">
<div class="topbar">
  <div class="controls">
    <button type="button" id="zoom-in" title="Acercar">+</button>
    <button type="button" id="zoom-out" title="Alejar">-</button>
    <button type="button" id="zoom-reset" title="Ver todo el periodo">Restablecer</button>
    <span class="range" id="range-label"></span>
  </div>
  <div class="brand">seventeen</div>
</div>
<div class="terminal">__TERMINAL__</div>
<div class="chart" id="chart-wrap">
__SVG__
<div id="tooltip"></div>
</div>
<div class="foot">Generado por tools/graficar_anomalias.py a partir de signals/signals.csv.
__WINDOW_TEXT__. Triangulo lleno: senal base (Z de 20 retornos previos, +-3 sigma).
Triangulo hueco: senal extendida (Z robusta >= 4.0, tamano minimo y rango expandido).
Rombo hueco: senal ampliada (mayor de Z clasica o robusta >= 2.8, mismo tamano y rango).
Cuadrado hueco: senal fuerte (movimiento grande >= 0.35 % / 0.50 %, rango >= 1.5x y evidencia >= 1.5 sigma).
Rueda del raton: zoom. Arrastrar: mover. Doble clic: restablecer. Cursor: hora y datos.
Hora de las senales: ET (New York). Datos: futuros MES=F y MNQ=F, velas de 5 min, sesion regular 09:30-16:00 ET.</div>
</div>
<script id="chart-data" type="application/json">__DATA__</script>
<script>__SCRIPT__</script>
</body>
</html>
"""
    return (
        template
        .replace("__TERMINAL__", html.escape(terminal))
        .replace("__SVG__", svg)
        .replace("__WINDOW_TEXT__", html.escape(window_text))
        .replace("__DATA__", data_json)
        .replace("__SCRIPT__", _INTERACTIVE_SCRIPT)
    )


# --------------------------------------------------------------------------- #
# Programa
# --------------------------------------------------------------------------- #

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dibuja la grafica blanca e interactiva de anomalias (SP 500 arriba, Nasdaq 100 abajo) "
        "con el canal +-3 sigma y los triangulos de senal, como en el video."
    )
    parser.add_argument("--csv", default=str(DEFAULT_CSV), help="archivo signals.csv del detector")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="archivo HTML de salida")
    parser.add_argument("--ultimas", type=int, default=8, help="senales a mostrar arriba (0 = ninguna)")
    parser.add_argument("--dias", type=int, default=10, help="dias mostrados en la grafica (0 = todo el historial)")
    parser.add_argument("--no-abrir", action="store_true", help="no abrir el navegador al terminar")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        rows, threshold = load_signals(Path(args.csv))
        html_text = render_html(rows, threshold, args.ultimas, args.dias)
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html_text, encoding="utf-8")
    except ChartError as exc:
        print(f"ERROR: {exc}", flush=True)
        return 1
    except OSError as exc:
        print(f"ERROR: sin permiso de escritura o ruta no valida: {exc}", flush=True)
        return 1

    resolved = out_path.resolve()
    print(f"Grafico guardado en: {resolved}")
    core_count = sum(1 for r in rows if r["signal"] != 0)
    ext_count = sum(1 for r in rows if r["signal"] == 0 and r.get("ext_signal", 0) != 0)
    wide_count = sum(1 for r in rows if r["signal"] == 0 and r.get("ext_signal", 0) == 0 and r.get("wide_signal", 0) != 0)
    strong_count = sum(
        1 for r in rows
        if r["signal"] == 0 and r.get("ext_signal", 0) == 0 and r.get("wide_signal", 0) == 0
        and r.get("strong_signal", 0) != 0
    )
    print(
        f"Senales dibujadas: {core_count + ext_count + wide_count + strong_count} "
        f"({core_count} base + {ext_count} extendidas + {wide_count} ampliadas + {strong_count} fuertes)"
    )
    if not args.no_abrir:
        webbrowser.open(resolved.as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
