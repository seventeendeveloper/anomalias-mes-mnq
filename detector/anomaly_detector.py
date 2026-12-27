#!/usr/bin/env python3
"""Detector de anomalias estadisticas S&P 500 / Nasdaq 100 (MNQ).

Logica reconstruida y verificada contra las capturas de @tradingstraty
(ver docs/spec.md). Resumen:

  Serie:  cierres de 5 minutos de los futuros de S&P 500 (MES=F) y
  Nasdaq 100 (MNQ=F), los mismos futuros que el grafico de ATAS.
  Sesion: rth = solo la sesion regular de EE. UU. (09:30-16:00 ET, lunes a
  viernes), que es donde aparecen las senales de los videos.
  Retorno r_t = ln(C_t / C_{t-1}). La vela de las 09:30 ET incluye el hueco
  nocturno porque C_{t-1} es el cierre del dia anterior. Si falta una vela
  dentro del dia, no se calcula retorno para esa vela (no se inventan datos).
  Z_t = (r_t - media(r_{t-20..t-1})) / desv_tipica_muestral(r_{t-20..t-1})
        (ventana de 20 retornos ANTERIORES, sin incluir la vela actual).
  Anomalia de un indice: |Z_t| >= 3.0.
  Senal simultanea positiva : Z_SP >= +3.0 y Z_NQ >= +3.0 -> compra.
  Senal simultanea negativa : Z_SP <= -3.0 y Z_NQ <= -3.0 -> venta.
  Signos opuestos o un solo indice: se registran, pero NO son senal.

Version 1.5.0 (senales extendida, ampliada y fuerte, solo cuando NO hay senal base):
  La senal base (CORE) del video no cambia. Ademas se marcan dos capas, con
  datos de velas ya cerradas y la misma ventana de 20 retornos previos:

  EXTENDIDA (EXT, confianza alta):
    - Z robusta (mediana y MAD de los 20 retornos previos, sin la vela actual):
      los dos indices con el mismo signo y |Z robusta| >= 4.0 en ambos.
      La Z robusta no se infla cuando un pico reciente esta en la ventana.
    - Tamano minimo real: |retorno SP| >= 0.0025 y |retorno NQ| >= 0.0035
      (0.25 % y 0.35 %), para no marcar micro-movimientos de un mercado quieto.
    - Participacion: rango de la vela (maximo - minimo) >= 1.5 veces la
      mediana de los 20 rangos anteriores, en los dos indices.

  AMPLIADA (WIDE, confianza media, solo si no hay CORE ni EXT):
    - En cada indice se toma la mayor evidencia entre Z clasica y Z robusta,
      del mismo signo que su retorno; el minimo de los dos indices debe ser
      >= 2.8. Asi entra el movimiento que queda entre 2.8 sigma y el umbral
      clasico de 3.0, o el que la Z clasica oculta por un pico previo.
    - Mismos filtros de tamano minimo (0.25 % / 0.35 %) y de rango (>= 1.5x)
      en los dos indices: no se marcan micro-movimientos.

  FUERTE (STRONG, confianza media, solo si no hay CORE, EXT ni WIDE):
    - Movimiento grande simultaneo: mismo signo y |retorno SP| >= 0.35 % y
      |retorno NQ| >= 0.50 %.
    - Participacion: rango de la vela >= 1.5 veces la mediana de los 20
      rangos previos en los dos indices.
    - Evidencia estadistica moderada: mayor de Z clasica o Z robusta, del
      mismo signo que el retorno, >= 1.5 en los dos indices.
    Captura movimientos grandes en dias volatiles donde la Z queda baja porque
    la propia volatilidad reciente infla la desviacion. Si faltan maximos o
    minimos, no se marca.

  Se marco la jerarquia CORE > EXT > WIDE > FUERTE: cada vela tiene como maximo una
  senal. Si faltan maximos/minimos, no se marca EXT, WIDE ni FUERTE (no se inventan
  datos). El backtest de estas reglas esta en tools/backtest_detector.py y
  signals/backtest.json.

Fiabilidad:
  - Las velas que aun no han cerrado (la vela incompleta actual de Yahoo) se
    descartan: una senal solo se publica sobre velas cerradas.
  - La hora ET se calcula con la regla de horario de verano de EE. UU.
  - Los archivos de salida se escriben juntos: si falla la escritura no se
    dejan archivos a medias.

Uso:
  python detector/anomaly_detector.py            # actualiza datos y senales
  python detector/anomaly_detector.py --help
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import statistics
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.5.0"

DEFAULT_INTERVAL = "5m"
DEFAULT_RANGE = "60d"
DEFAULT_WINDOW = 20
DEFAULT_THRESHOLD = 3.0
DEFAULT_BARSIZE_SECONDS = 300
DEFAULT_SYMBOLS = {"SP": "MES=F", "NQ": "MNQ=F"}
DEFAULT_SESSION = "rth"
DEFAULT_LAST = 10
DEFAULT_EXTENDED = True
EXT_ROBUST_THRESHOLD = 4.0
EXT_MIN_SP_RETURN = 0.0025
EXT_MIN_NQ_RETURN = 0.0035
EXT_RANGE_MULT = 1.5
WIDE_HYBRID_THRESHOLD = 2.8
WIDE_MIN_SP_RETURN = 0.0025
WIDE_MIN_NQ_RETURN = 0.0035
WIDE_RANGE_MULT = 1.5
STRONG_MIN_SP_RETURN = 0.0035
STRONG_MIN_NQ_RETURN = 0.0050
STRONG_RANGE_MULT = 1.5
STRONG_HYBRID_THRESHOLD = 1.5
RTH_START_MINUTE = 9 * 60 + 30
RTH_END_MINUTE = 16 * 60
SESSIONS = ("rth", "all")

YAHOO_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    "?interval={interval}&range={range}"
)
HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AnomalyDetector/1.0",
    "Accept": "application/json",
}

CSV_COLUMNS = [
    "utc_epoch",
    "utc_iso",
    "et_iso",
    "sp_return",
    "sp_z",
    "nq_return",
    "nq_z",
    "sp_upper",
    "sp_lower",
    "nq_upper",
    "nq_lower",
    "sp_anomaly",
    "nq_anomaly",
    "signal",
    "sp_rz",
    "nq_rz",
    "sp_range_ratio",
    "nq_range_ratio",
    "ext_signal",
    "wide_signal",
    "strong_signal",
]

EXT_SIGNAL_TEXT = {
    1: "ANOMALIA POSITIVA SIMULTANEA (EXTENDIDA)",
    -1: "ANOMALIA NEGATIVA SIMULTANEA (EXTENDIDA)",
}

WIDE_SIGNAL_TEXT = {
    1: "ANOMALIA POSITIVA SIMULTANEA (AMPLIADA)",
    -1: "ANOMALIA NEGATIVA SIMULTANEA (AMPLIADA)",
}

STRONG_SIGNAL_TEXT = {
    1: "ANOMALIA POSITIVA SIMULTANEA (FUERTE)",
    -1: "ANOMALIA NEGATIVA SIMULTANEA (FUERTE)",
}

SIGNAL_TEXT = {
    1: "ANOMALIA POSITIVA SIMULTANEA",
    -1: "ANOMALIA NEGATIVA SIMULTANEA",
}

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = PROJECT_ROOT / "signals"


class DetectorError(Exception):
    """Error controlado del detector (datos o red)."""


# --------------------------------------------------------------------------- #
# Tiempo
# --------------------------------------------------------------------------- #

def _nth_sunday(year: int, month: int, n: int) -> dt.date:
    first = dt.date(year, month, 1)
    offset = (6 - first.weekday()) % 7
    return first + dt.timedelta(days=offset + 7 * (n - 1))


def eastern_offset_hours(utc_dt: dt.datetime) -> int:
    """Horas a sumar a UTC para obtener la hora del Este de EE. UU. (-5 o -4).

    Regla de EE. UU.: horario de verano desde el segundo domingo de marzo a las
    02:00 locales (07:00 UTC) hasta el primer domingo de noviembre a las 02:00
    locales (06:00 UTC). No necesita el paquete tzdata.
    """
    year = utc_dt.year
    start = dt.datetime.combine(_nth_sunday(year, 3, 2), dt.time(7, 0), tzinfo=dt.timezone.utc)
    end = dt.datetime.combine(_nth_sunday(year, 11, 1), dt.time(6, 0), tzinfo=dt.timezone.utc)
    return -4 if start <= utc_dt < end else -5


def to_eastern(epoch: int) -> dt.datetime:
    """Fecha y hora en hora del Este de EE. UU. (objeto con zona fija ET)."""
    utc_dt = dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc)
    offset = dt.timedelta(hours=eastern_offset_hours(utc_dt))
    return utc_dt.astimezone(dt.timezone(offset, "ET"))


def _utc_iso(epoch: int) -> str:
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _et_iso(epoch: int) -> str:
    return to_eastern(epoch).strftime("%Y-%m-%d %H:%M")


def _utc_text(epoch: int) -> str:
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# --------------------------------------------------------------------------- #
# Datos
# --------------------------------------------------------------------------- #

_INTERVAL_RE = re.compile(r"^(\d+)([mhd])$")


def interval_to_seconds(interval: str) -> int:
    """Segundos por vela de un intervalo de Yahoo: 5m, 15m, 1h o 1d."""
    match = _INTERVAL_RE.match((interval or "").strip().lower())
    if not match or int(match.group(1)) <= 0:
        raise DetectorError(f"Intervalo no valido: {interval!r}. Usa por ejemplo 5m, 15m, 1h o 1d.")
    multiplier = {"m": 60, "h": 3600, "d": 86400}[match.group(2)]
    return int(match.group(1)) * multiplier


def filter_complete_bars(
    closes: dict[int, float], bar_seconds: int, now_epoch: int
) -> tuple[dict[int, float], int]:
    """Quita las velas que aun no han cerrado (la vela incompleta actual).

    Una vela con marca de tiempo `t` ocupa [t, t + bar_seconds). Solo se conserva
    si ya cerro: t + bar_seconds <= now_epoch.
    Devuelve (velas completas, numero de velas descartadas).
    """
    if bar_seconds <= 0:
        raise DetectorError("Los segundos por vela deben ser positivos")
    complete = {ts: close for ts, close in closes.items() if ts + bar_seconds <= now_epoch}
    return complete, len(closes) - len(complete)


def filter_session(closes: dict[int, float], session: str = DEFAULT_SESSION) -> tuple[dict[int, float], int]:
    """Filtra las velas por sesion. Devuelve (velas, numero de velas descartadas).

    rth: lunes a viernes, de 09:30 a 16:00 hora del Este (sin incluir las 16:00).
    all: todas las velas (24 horas de futuros).
    """
    if session not in SESSIONS:
        raise DetectorError(f"Sesion no valida: {session!r}. Usa rth o all.")
    if session == "all":
        return dict(closes), 0
    out: dict[int, float] = {}
    for epoch, close in closes.items():
        et = to_eastern(epoch)
        minute = et.hour * 60 + et.minute
        if et.weekday() < 5 and RTH_START_MINUTE <= minute < RTH_END_MINUTE:
            out[epoch] = close
    return out, len(closes) - len(out)


def fetch_bars(
    symbol: str,
    interval: str = DEFAULT_INTERVAL,
    range_: str = DEFAULT_RANGE,
    timeout: float = 30.0,
    retries: int = 2,
) -> dict[int, dict]:
    """Velas de Yahoo Finance: {epoch_utc: {"close", "high", "low"}}.

    `high` y `low` pueden ser None si Yahoo no los da; nunca se inventan.
    Reintenta en fallos de red.
    """
    url = YAHOO_URL.format(symbol=urllib.parse.quote(symbol), interval=interval, range=range_)
    last_error: Exception | None = None

    for attempt in range(retries + 1):
        try:
            request = urllib.request.Request(url, headers=HTTP_HEADERS)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))

            chart = payload.get("chart") or {}
            if chart.get("error"):
                raise DetectorError(f"Yahoo devolvio un error para {symbol}: {chart['error']}")
            results = chart.get("result") or []
            if not results:
                raise DetectorError(f"Yahoo no devolvio datos para {symbol}")

            result = results[0]
            timestamps = result.get("timestamp") or []
            quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
            closes = quote.get("close") or []
            highs = quote.get("high") or []
            lows = quote.get("low") or []

            def pick(values, index: int) -> float | None:
                if index >= len(values) or values[index] is None:
                    return None
                try:
                    value = float(values[index])
                except (TypeError, ValueError):
                    return None
                return value if math.isfinite(value) else None

            out: dict[int, dict] = {}
            for index, stamp in enumerate(timestamps):
                close = pick(closes, index)
                if close is None or close <= 0:
                    continue
                high = pick(highs, index)
                low = pick(lows, index)
                if high is not None and high <= 0:
                    high = None
                if low is not None and low <= 0:
                    low = None
                out[int(stamp)] = {"close": close, "high": high, "low": low}

            if not out:
                raise DetectorError(f"Yahoo no devolvio cierres validos para {symbol}")
            return out

        except (urllib.error.URLError, TimeoutError, OSError, ValueError, DetectorError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))

    raise DetectorError(f"No se pudieron obtener datos de {symbol}: {last_error}")


def fetch_closes(
    symbol: str,
    interval: str = DEFAULT_INTERVAL,
    range_: str = DEFAULT_RANGE,
    timeout: float = 30.0,
    retries: int = 2,
) -> dict[int, float]:
    """Cierres de Yahoo Finance: {epoch_utc: cierre}. Reintenta en fallos de red."""
    bars = fetch_bars(symbol, interval, range_, timeout, retries)
    return {stamp: bar["close"] for stamp, bar in bars.items()}


def range_from_bars(bars: dict[int, dict]) -> dict[int, float | None]:
    """Rango (maximo - minimo) de cada vela. None si falta el maximo o el minimo."""
    out: dict[int, float | None] = {}
    for stamp, bar in bars.items():
        high = bar.get("high")
        low = bar.get("low")
        if high is None or low is None:
            out[stamp] = None
        else:
            out[stamp] = max(0.0, high - low)
    return out


# --------------------------------------------------------------------------- #
# Calculo
# --------------------------------------------------------------------------- #

def log_returns(
    epochs: list[int], closes: dict[int, float], bar_seconds: int | None = None
) -> list[float | None]:
    """r_t = ln(C_t / C_{t-1}) sobre la serie de velas dadas (None si falta dato).

    Si se indica `bar_seconds`, la vela anterior debe estar exactamente un
    intervalo antes, salvo que sea otro dia (hueco nocturno de la sesion
    regular). Asi un hueco dentro del dia no se convierte en un retorno falso.
    """
    out: list[float | None] = []
    for i, epoch in enumerate(epochs):
        if i == 0:
            out.append(None)
            continue
        previous_epoch = epochs[i - 1]
        if bar_seconds is not None and bar_seconds > 0:
            if epoch - previous_epoch != bar_seconds:
                if to_eastern(epoch).date() == to_eastern(previous_epoch).date():
                    out.append(None)
                    continue
        previous = closes.get(previous_epoch)
        current = closes.get(epoch)
        if previous is None or current is None or previous <= 0 or current <= 0:
            out.append(None)
            continue
        out.append(math.log(current / previous))
    return out


def rolling_stats(
    returns: list[float | None], window: int
) -> list[tuple[float, float] | None]:
    """(media, desviacion tipica muestral) de los `window` retornos previos.

    La ventana excluye el retorno actual (sin lookahead). Devuelve None cuando
    no hay ventana completa, algun retorno de la ventana falta o la desviacion
    es cero.
    """
    if window < 2:
        raise DetectorError("La ventana debe ser al menos 2")
    out: list[tuple[float, float] | None] = [None] * len(returns)
    for i in range(len(returns)):
        current = returns[i]
        if current is None or i < window:
            continue
        sample = returns[i - window:i]
        if any(x is None for x in sample):
            continue
        mean = sum(sample) / window
        variance = sum((x - mean) ** 2 for x in sample) / (window - 1)
        if variance <= 0:
            continue
        out[i] = (mean, math.sqrt(variance))
    return out


def rolling_z(returns: list[float | None], window: int) -> list[float | None]:
    """Z de cada retorno contra la media y desviacion de los `window` retornos previos."""
    stats = rolling_stats(returns, window)
    z: list[float | None] = [None] * len(returns)
    for i, item in enumerate(stats):
        if item is None:
            continue
        mean, sd = item
        z[i] = (returns[i] - mean) / sd
    return z


def rolling_robust_z(returns: list[float | None], window: int) -> list[float | None]:
    """Z robusta: (r - mediana) / (1.4826 * MAD) de los `window` retornos previos.

    La ventana excluye el retorno actual (sin lookahead). Es menos sensible que
    la Z clasica a que un pico reciente este dentro de la ventana e infle la
    desviacion tipica. Devuelve None si falta la ventana, hay datos ausentes o
    la escala MAD es cero.
    """
    if window < 2:
        raise DetectorError("La ventana debe ser al menos 2")
    out: list[float | None] = [None] * len(returns)
    for i in range(len(returns)):
        current = returns[i]
        if current is None or i < window:
            continue
        sample = returns[i - window:i]
        if any(x is None for x in sample):
            continue
        median = statistics.median(sample)
        mad = statistics.median([abs(x - median) for x in sample])
        scale = 1.4826 * mad
        if scale <= 0:
            continue
        out[i] = (current - median) / scale
    return out


def anomaly_flag(z: float | None, threshold: float) -> int:
    """1 = anomalia positiva, -1 = anomalia negativa, 0 = sin anomalia."""
    if z is None:
        return 0
    if z >= threshold:
        return 1
    if z <= -threshold:
        return -1
    return 0


def classify(sp_flag: int, nq_flag: int) -> tuple[int, str]:
    """Devuelve (signal, tipo). signal: 1 positiva simultanea, -1 negativa, 0 ninguna."""
    if sp_flag > 0 and nq_flag > 0:
        return 1, "ANOMALIA POSITIVA SIMULTANEA"
    if sp_flag < 0 and nq_flag < 0:
        return -1, "ANOMALIA NEGATIVA SIMULTANEA"
    if sp_flag != 0 and nq_flag != 0:
        return 0, "ANOMALIA DE SIGNOS OPUESTOS"
    if sp_flag != 0:
        return 0, "ANOMALIA SOLO SP"
    if nq_flag != 0:
        return 0, "ANOMALIA SOLO NQ"
    return 0, ""


def _range_ratios(rows: list[dict], ranges: dict[int, float | None] | None, window: int) -> list[float | None]:
    """Rango de cada vela dividido por la mediana de los `window` rangos previos."""
    out: list[float | None] = [None] * len(rows)
    if not ranges:
        return out
    for j in range(len(rows)):
        current = ranges.get(rows[j]["epoch"])
        if current is None or j < window:
            continue
        previous = [ranges.get(rows[k]["epoch"]) for k in range(j - window, j)]
        if any(v is None for v in previous):
            continue
        median = statistics.median(previous)
        if median <= 0:
            continue
        out[j] = current / median
    return out


def hybrid_score(ret: float, z: float | None, robust_z: float | None) -> float:
    """Mayor evidencia (Z clasica o robusta) del mismo signo que el retorno, en valor absoluto."""
    if ret == 0:
        return 0.0
    sign = 1 if ret > 0 else -1
    best = 0.0
    for value in (z, robust_z):
        if value is not None and value * sign > 0:
            best = max(best, abs(value))
    return best


def ext_conditions(row: dict) -> bool:
    """Cumple las condiciones de la senal extendida (EXT) sin mirar la jerarquia."""
    sp_ret = row["sp_return"]
    nq_ret = row["nq_return"]
    if sp_ret * nq_ret <= 0:
        return False
    if abs(sp_ret) < EXT_MIN_SP_RETURN or abs(nq_ret) < EXT_MIN_NQ_RETURN:
        return False
    sp_ratio = row.get("sp_range_ratio")
    nq_ratio = row.get("nq_range_ratio")
    if sp_ratio is None or nq_ratio is None:
        return False
    if sp_ratio < EXT_RANGE_MULT or nq_ratio < EXT_RANGE_MULT:
        return False
    sp_rz = row.get("sp_rz")
    nq_rz = row.get("nq_rz")
    if sp_rz is None or nq_rz is None:
        return False
    return sp_rz * nq_rz > 0 and min(abs(sp_rz), abs(nq_rz)) >= EXT_ROBUST_THRESHOLD


def wide_conditions(row: dict) -> bool:
    """Cumple las condiciones de la senal ampliada (WIDE) sin mirar la jerarquia."""
    sp_ret = row["sp_return"]
    nq_ret = row["nq_return"]
    if sp_ret * nq_ret <= 0:
        return False
    if abs(sp_ret) < WIDE_MIN_SP_RETURN or abs(nq_ret) < WIDE_MIN_NQ_RETURN:
        return False
    sp_ratio = row.get("sp_range_ratio")
    nq_ratio = row.get("nq_range_ratio")
    if sp_ratio is None or nq_ratio is None:
        return False
    if sp_ratio < WIDE_RANGE_MULT or nq_ratio < WIDE_RANGE_MULT:
        return False
    sp_hybrid = hybrid_score(sp_ret, row.get("sp_z"), row.get("sp_rz"))
    nq_hybrid = hybrid_score(nq_ret, row.get("nq_z"), row.get("nq_rz"))
    return min(sp_hybrid, nq_hybrid) >= WIDE_HYBRID_THRESHOLD


def strong_conditions(row: dict) -> bool:
    """Cumple las condiciones de la senal fuerte (STRONG) sin mirar la jerarquia."""
    sp_ret = row["sp_return"]
    nq_ret = row["nq_return"]
    if sp_ret * nq_ret <= 0:
        return False
    if abs(sp_ret) < STRONG_MIN_SP_RETURN or abs(nq_ret) < STRONG_MIN_NQ_RETURN:
        return False
    sp_ratio = row.get("sp_range_ratio")
    nq_ratio = row.get("nq_range_ratio")
    if sp_ratio is None or nq_ratio is None:
        return False
    if sp_ratio < STRONG_RANGE_MULT or nq_ratio < STRONG_RANGE_MULT:
        return False
    sp_hybrid = hybrid_score(sp_ret, row.get("sp_z"), row.get("sp_rz"))
    nq_hybrid = hybrid_score(nq_ret, row.get("nq_z"), row.get("nq_rz"))
    return min(sp_hybrid, nq_hybrid) >= STRONG_HYBRID_THRESHOLD


def _mark_extended_signals(rows: list[dict], extended: bool) -> None:
    """Anade `ext_signal`, `ext_kind`, `wide_signal`, `wide_kind`, `strong_signal` y `strong_kind`.

    Jerarquia CORE > EXT > WIDE > FUERTE.
    """
    for row in rows:
        row["ext_signal"] = 0
        row["ext_kind"] = ""
        row["wide_signal"] = 0
        row["wide_kind"] = ""
        row["strong_signal"] = 0
        row["strong_kind"] = ""
        if not extended or row["signal"] != 0:
            continue
        if ext_conditions(row):
            row["ext_signal"] = 1 if row["sp_return"] > 0 else -1
            row["ext_kind"] = EXT_SIGNAL_TEXT[row["ext_signal"]]
            continue
        if wide_conditions(row):
            row["wide_signal"] = 1 if row["sp_return"] > 0 else -1
            row["wide_kind"] = WIDE_SIGNAL_TEXT[row["wide_signal"]]
            continue
        if strong_conditions(row):
            row["strong_signal"] = 1 if row["sp_return"] > 0 else -1
            row["strong_kind"] = STRONG_SIGNAL_TEXT[row["strong_signal"]]


def build_rows(
    sp_closes: dict[int, float],
    nq_closes: dict[int, float],
    window: int = DEFAULT_WINDOW,
    threshold: float = DEFAULT_THRESHOLD,
    bar_seconds: int = DEFAULT_BARSIZE_SECONDS,
    sp_ranges: dict[int, float | None] | None = None,
    nq_ranges: dict[int, float | None] | None = None,
    extended: bool = DEFAULT_EXTENDED,
) -> list[dict]:
    """Filas por vela comun a ambos indices, con retorno, Z, anomalia, senal y senal extendida.

    La senal base (`signal`) no cambia. La extendida (`ext_signal`) solo puede
    aparecer cuando `signal` es 0; ver las condiciones en el docstring del modulo.
    """
    epochs = sorted(set(sp_closes) & set(nq_closes))
    if len(epochs) <= window + 1:
        raise DetectorError(
            f"Historial insuficiente: {len(epochs)} velas comunes para una ventana de {window}"
        )

    sp_returns = log_returns(epochs, sp_closes, bar_seconds)
    nq_returns = log_returns(epochs, nq_closes, bar_seconds)
    sp_stats = rolling_stats(sp_returns, window)
    nq_stats = rolling_stats(nq_returns, window)
    sp_robust = rolling_robust_z(sp_returns, window)
    nq_robust = rolling_robust_z(nq_returns, window)

    rows: list[dict] = []
    for i, epoch in enumerate(epochs):
        st_sp = sp_stats[i]
        st_nq = nq_stats[i]
        if st_sp is None or st_nq is None:
            continue
        sp_mean, sp_sd = st_sp
        nq_mean, nq_sd = st_nq
        sp_z = (sp_returns[i] - sp_mean) / sp_sd
        nq_z = (nq_returns[i] - nq_mean) / nq_sd
        sp_flag = anomaly_flag(sp_z, threshold)
        nq_flag = anomaly_flag(nq_z, threshold)
        signal, kind = classify(sp_flag, nq_flag)
        rows.append(
            {
                "epoch": epoch,
                "utc": _utc_iso(epoch),
                "utc_text": _utc_text(epoch),
                "et": _et_iso(epoch),
                "sp_return": sp_returns[i],
                "sp_z": sp_z,
                "sp_upper": sp_mean + threshold * sp_sd,
                "sp_lower": sp_mean - threshold * sp_sd,
                "nq_return": nq_returns[i],
                "nq_z": nq_z,
                "nq_upper": nq_mean + threshold * nq_sd,
                "nq_lower": nq_mean - threshold * nq_sd,
                "sp_flag": sp_flag,
                "nq_flag": nq_flag,
                "signal": signal,
                "kind": kind,
                "sp_rz": sp_robust[i],
                "nq_rz": nq_robust[i],
                "wide_signal": 0,
                "wide_kind": "",
                "strong_signal": 0,
                "strong_kind": "",
            }
        )
    if not rows:
        raise DetectorError("No se pudo calcular ningun Z (historial demasiado corto o datos vacios)")
    sp_ratios = _range_ratios(rows, sp_ranges, window)
    nq_ratios = _range_ratios(rows, nq_ranges, window)
    for row, sp_ratio, nq_ratio in zip(rows, sp_ratios, nq_ratios):
        row["sp_range_ratio"] = sp_ratio
        row["nq_range_ratio"] = nq_ratio
    _mark_extended_signals(rows, extended)
    validate_rows(rows, threshold)
    return rows


def validate_rows(rows: list[dict], threshold: float) -> None:
    """Comprueba que cada fila es coherente antes de publicarla.

    Evita publicar datos inventados o contradictorios: vela creciente, valores
    finitos, bandas ordenadas, Z acorde con la bandera, senal acorde con las
    dos banderas y senal extendida acorde con sus condiciones.
    """
    previous_epoch: int | None = None
    for j, row in enumerate(rows):
        epoch = row["epoch"]
        if previous_epoch is not None and epoch <= previous_epoch:
            raise DetectorError(f"Velas desordenadas o repetidas en {epoch}")
        previous_epoch = epoch
        values = (
            row["sp_return"], row["sp_z"], row["sp_upper"], row["sp_lower"],
            row["nq_return"], row["nq_z"], row["nq_upper"], row["nq_lower"],
        )
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
            raise DetectorError(f"Valor no finito en la vela {row['utc']}")
        if not (row["sp_lower"] < row["sp_upper"] and row["nq_lower"] < row["nq_upper"]):
            raise DetectorError(f"Canal invertido en la vela {row['utc']}")
        sp_flag = anomaly_flag(row["sp_z"], threshold)
        nq_flag = anomaly_flag(row["nq_z"], threshold)
        signal, kind = classify(sp_flag, nq_flag)
        if row["sp_flag"] != sp_flag or row["nq_flag"] != nq_flag:
            raise DetectorError(f"Bandera de anomalia incoherente en la vela {row['utc']}")
        if row["signal"] != signal or row["kind"] != kind:
            raise DetectorError(f"Senal incoherente en la vela {row['utc']}")
        for key in ("sp_rz", "nq_rz", "sp_range_ratio", "nq_range_ratio"):
            value = row.get(key)
            if value is not None and not (isinstance(value, (int, float)) and math.isfinite(value)):
                raise DetectorError(f"Valor no finito ({key}) en la vela {row['utc']}")
        ext_signal = row.get("ext_signal", 0)
        ext_kind = row.get("ext_kind", "")
        if ext_signal not in (-1, 0, 1):
            raise DetectorError(f"Senal extendida no valida en la vela {row['utc']}")
        if ext_signal != 0:
            if row["signal"] != 0:
                raise DetectorError(f"Senal extendida sobre una senal base en la vela {row['utc']}")
            sp_rz = row.get("sp_rz")
            nq_rz = row.get("nq_rz")
            sp_ratio = row.get("sp_range_ratio")
            nq_ratio = row.get("nq_range_ratio")
            valid = (
                sp_rz is not None and nq_rz is not None
                and sp_rz * nq_rz > 0 and min(abs(sp_rz), abs(nq_rz)) >= EXT_ROBUST_THRESHOLD
                and row["sp_return"] * row["nq_return"] > 0
                and abs(row["sp_return"]) >= EXT_MIN_SP_RETURN
                and abs(row["nq_return"]) >= EXT_MIN_NQ_RETURN
                and sp_ratio is not None and nq_ratio is not None
                and sp_ratio >= EXT_RANGE_MULT and nq_ratio >= EXT_RANGE_MULT
                and (1 if row["sp_return"] > 0 else -1) == ext_signal
                and EXT_SIGNAL_TEXT[ext_signal] == ext_kind
            )
            if not valid:
                raise DetectorError(f"Senal extendida incoherente en la vela {row['utc']}")
        elif ext_kind:
            raise DetectorError(f"Tipo extendido sin senal extendida en la vela {row['utc']}")
        wide_signal = row.get("wide_signal", 0)
        wide_kind = row.get("wide_kind", "")
        if wide_signal not in (-1, 0, 1):
            raise DetectorError(f"Senal ampliada no valida en la vela {row['utc']}")
        if wide_signal != 0:
            if row["signal"] != 0 or ext_signal != 0:
                raise DetectorError(f"Senal ampliada sobre otra senal en la vela {row['utc']}")
            if not wide_conditions(row):
                raise DetectorError(f"Senal ampliada incoherente en la vela {row['utc']}")
            if (1 if row["sp_return"] > 0 else -1) != wide_signal or WIDE_SIGNAL_TEXT[wide_signal] != wide_kind:
                raise DetectorError(f"Senal ampliada incoherente en la vela {row['utc']}")
        elif wide_kind:
            raise DetectorError(f"Tipo ampliado sin senal ampliada en la vela {row['utc']}")
        strong_signal = row.get("strong_signal", 0)
        strong_kind = row.get("strong_kind", "")
        if strong_signal not in (-1, 0, 1):
            raise DetectorError(f"Senal fuerte no valida en la vela {row['utc']}")
        if strong_signal != 0:
            if row["signal"] != 0 or ext_signal != 0 or wide_signal != 0:
                raise DetectorError(f"Senal fuerte sobre otra senal en la vela {row['utc']}")
            if not strong_conditions(row):
                raise DetectorError(f"Senal fuerte incoherente en la vela {row['utc']}")
            if (1 if row["sp_return"] > 0 else -1) != strong_signal or STRONG_SIGNAL_TEXT[strong_signal] != strong_kind:
                raise DetectorError(f"Senal fuerte incoherente en la vela {row['utc']}")
        elif strong_kind:
            raise DetectorError(f"Tipo fuerte sin senal fuerte en la vela {row['utc']}")


# --------------------------------------------------------------------------- #
# Salidas
# --------------------------------------------------------------------------- #

def _write_outputs(files: dict[Path, str]) -> None:
    """Escribe varios archivos juntos: primero los temporales y luego los sustituye."""
    staged: list[tuple[str, Path]] = []
    try:
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
            staged.append((tmp_name, path))
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
        for tmp_name, path in staged:
            os.replace(tmp_name, path)
    except BaseException:
        for tmp_name, _ in staged:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _atomic_write(path: Path, text: str) -> None:
    _write_outputs({path: text})


def render_csv(rows: list[dict], meta: dict) -> str:
    lines: list[str] = []
    header = (
        f"# detector=atas-anomaly-statistical v{meta['version']}; "
        f"sp_symbol={meta['sp_symbol']}; nq_symbol={meta['nq_symbol']}; "
        f"interval={meta['interval']}; window={meta['window']}; "
        f"threshold={meta['threshold']}; signal_timeframe_seconds={meta['bar_seconds']}; "
        f"generated_utc={meta['generated_utc']}"
    )
    lines.append(header)
    out = []

    class _Collector:
        def write(self, value: str) -> int:
            out.append(value)
            return len(value)

    def opt(value, spec: str) -> str:
        return "" if value is None else format(value, spec)

    writer = csv.writer(_Collector(), lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            [
                row["epoch"],
                row["utc"],
                row["et"],
                f"{row['sp_return']:.8f}",
                f"{row['sp_z']:.6f}",
                f"{row['nq_return']:.8f}",
                f"{row['nq_z']:.6f}",
                f"{row['sp_upper']:.8f}",
                f"{row['sp_lower']:.8f}",
                f"{row['nq_upper']:.8f}",
                f"{row['nq_lower']:.8f}",
                row["sp_flag"],
                row["nq_flag"],
                row["signal"],
                opt(row.get("sp_rz"), ".6f"),
                opt(row.get("nq_rz"), ".6f"),
                opt(row.get("sp_range_ratio"), ".4f"),
                opt(row.get("nq_range_ratio"), ".4f"),
                row.get("ext_signal", 0),
                row.get("wide_signal", 0),
                row.get("strong_signal", 0),
            ]
        )
    return "\n".join(lines) + "\n" + "".join(out)


def _signal_json(row: dict, signal: int, tier: str) -> dict:
    item = {
        "utc": row["utc"],
        "utc_epoch": row["epoch"],
        "et": row["et"],
        "tier": tier,
        "direction": "POSITIVE_SIMULTANEOUS" if signal > 0 else "NEGATIVE_SIMULTANEOUS",
        "bias": "LONG" if signal > 0 else "SHORT",
        "sp_return": round(row["sp_return"], 8),
        "sp_z": round(row["sp_z"], 4),
        "nq_return": round(row["nq_return"], 8),
        "nq_z": round(row["nq_z"], 4),
    }
    if tier in ("EXTENDED", "WIDE", "STRONG"):
        item["sp_robust_z"] = round(row["sp_rz"], 4)
        item["nq_robust_z"] = round(row["nq_rz"], 4)
        item["sp_range_ratio"] = round(row["sp_range_ratio"], 3)
        item["nq_range_ratio"] = round(row["nq_range_ratio"], 3)
    return item


def render_json(rows: list[dict], meta: dict) -> str:
    signals = []
    extended = []
    wide = []
    strong = []
    anomalies = []
    for row in rows:
        if row["signal"] != 0:
            signals.append(_signal_json(row, row["signal"], "CORE"))
        elif row.get("ext_signal", 0) != 0:
            extended.append(_signal_json(row, row["ext_signal"], "EXTENDED"))
        elif row.get("wide_signal", 0) != 0:
            wide.append(_signal_json(row, row["wide_signal"], "WIDE"))
        elif row.get("strong_signal", 0) != 0:
            strong.append(_signal_json(row, row["strong_signal"], "STRONG"))
        elif row["sp_flag"] != 0 or row["nq_flag"] != 0:
            anomalies.append(
                {
                    "utc": row["utc"],
                    "et": row["et"],
                    "kind": row["kind"],
                    "sp_z": round(row["sp_z"], 4),
                    "nq_z": round(row["nq_z"], 4),
                }
            )
    payload = {
        "meta": meta,
        "counts": {
            "bars": len(rows),
            "positive_simultaneous": sum(1 for r in rows if r["signal"] > 0),
            "negative_simultaneous": sum(1 for r in rows if r["signal"] < 0),
            "extended_simultaneous": len(extended),
            "wide_simultaneous": len(wide),
            "strong_simultaneous": len(strong),
            "single_or_mixed_anomalies": len(anomalies),
        },
        "signals": signals,
        "extended_signals": extended,
        "wide_signals": wide,
        "strong_signals": strong,
        "other_anomalies": anomalies,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def render_atas_payload(rows: list[dict]) -> str:
    """Lista compacta de senales para el indicador de ATAS (signals/atas_senales.txt).

    Formato por senal: utc_epoch|signal|sp_z|nq_z|sp_return|nq_return|hora_ET|tipo
    tipo = CORE (senal base), EXT (senal extendida), WIDE (senal ampliada) o STRONG (senal fuerte).
    Las senales se separan con ';'. Incluye filas con signal, ext_signal, wide_signal o strong_signal distinto de 0.
    """
    parts = []
    for row in rows:
        if row["signal"] != 0:
            tier, value = "CORE", row["signal"]
        elif row.get("ext_signal", 0) != 0:
            tier, value = "EXT", row["ext_signal"]
        elif row.get("wide_signal", 0) != 0:
            tier, value = "WIDE", row["wide_signal"]
        elif row.get("strong_signal", 0) != 0:
            tier, value = "STRONG", row["strong_signal"]
        else:
            continue
        parts.append(
            "|".join(
                [
                    str(row["epoch"]),
                    str(value),
                    f"{row['sp_z']:.4f}",
                    f"{row['nq_z']:.4f}",
                    f"{row['sp_return']:.8f}",
                    f"{row['nq_return']:.8f}",
                    row["et"],
                    tier,
                ]
            )
        )
    return ";".join(parts) + "\n"


def render_report(rows: list[dict], meta: dict, last: int = DEFAULT_LAST) -> str:
    core = [r for r in rows if r["signal"] != 0]
    extended = [r for r in rows if r["signal"] == 0 and r.get("ext_signal", 0) != 0]
    wide = [r for r in rows if r["signal"] == 0 and r.get("ext_signal", 0) == 0 and r.get("wide_signal", 0) != 0]
    strong = [
        r for r in rows
        if r["signal"] == 0 and r.get("ext_signal", 0) == 0 and r.get("wide_signal", 0) == 0
        and r.get("strong_signal", 0) != 0
    ]
    signals = [r for r in rows if r["signal"] != 0 or r.get("ext_signal", 0) != 0 or r.get("wide_signal", 0) != 0 or r.get("strong_signal", 0) != 0]
    others = [
        r for r in rows
        if r["signal"] == 0 and r.get("ext_signal", 0) == 0 and r.get("wide_signal", 0) == 0 and r.get("strong_signal", 0) == 0
        and (r["sp_flag"] != 0 or r["nq_flag"] != 0)
    ]
    lines: list[str] = []
    lines.append("=== DETECTOR DE ANOMALIAS ESTADISTICAS (MES / MNQ: S&P 500 / NASDAQ 100) ===")
    lines.append(
        f"Datos: {meta['sp_symbol']} y {meta['nq_symbol']}, velas de {meta['interval']} | "
        f"sesion {meta.get('session', DEFAULT_SESSION)} | "
        f"ventana {meta['window']} | umbral +-{meta['threshold']:.1f} sigma"
    )
    lines.append(
        f"Rango: {rows[0]['utc_text']} -> {rows[-1]['utc_text']} ({len(rows)} velas analizadas)"
    )
    lines.append(
        f"Senales base simultaneas: {sum(1 for r in core if r['signal'] > 0)} positivas, "
        f"{sum(1 for r in core if r['signal'] < 0)} negativas | "
        f"senales extendidas: {len(extended)} | senales ampliadas: {len(wide)} | "
        f"senales fuertes: {len(strong)} | "
        f"otras anomalias (sin senal): {len(others)}"
    )
    if meta.get("extended", True):
        lines.append(
            f"Senal extendida: Z robusta >= {EXT_ROBUST_THRESHOLD:.1f} en ambos indices | "
            f"|ret SP| >= {EXT_MIN_SP_RETURN * 100:.2f} % y |ret NQ| >= {EXT_MIN_NQ_RETURN * 100:.2f} % | "
            f"rango >= {EXT_RANGE_MULT:.1f}x la mediana de los 20 rangos previos"
        )
        lines.append(
            f"Senal ampliada (si no hay base ni extendida): mayor de Z clasica o robusta >= "
            f"{WIDE_HYBRID_THRESHOLD:.1f} en ambos indices | "
            f"|ret SP| >= {WIDE_MIN_SP_RETURN * 100:.2f} % y |ret NQ| >= {WIDE_MIN_NQ_RETURN * 100:.2f} % | "
            f"rango >= {WIDE_RANGE_MULT:.1f}x"
        )
        lines.append(
            f"Senal fuerte (si no hay base, extendida ni ampliada): mismo signo y "
            f"|ret SP| >= {STRONG_MIN_SP_RETURN * 100:.2f} % y |ret NQ| >= {STRONG_MIN_NQ_RETURN * 100:.2f} % | "
            f"rango >= {STRONG_RANGE_MULT:.1f}x en ambos | "
            f"mayor de Z clasica o robusta >= {STRONG_HYBRID_THRESHOLD:.1f} en ambos"
        )
    lines.append(f"Generado: {meta['generated_utc']}")
    dropped = meta.get("incomplete_bars_dropped", 0)
    if dropped:
        lines.append(f"Velas incompletas descartadas (aun sin cerrar): {dropped}")
    lines.append("")
    shown = signals[-last:] if last > 0 else []
    if not shown:
        lines.append("No hay senales simultaneas en el rango descargado.")
    for row in shown:
        if row["signal"] != 0:
            kind = row["kind"]
            detail = ""
        elif row.get("ext_signal", 0) != 0:
            kind = row.get("ext_kind", "")
            detail = f"Extendida ({'positiva' if row['ext_signal'] > 0 else 'negativa'}): "
        elif row.get("wide_signal", 0) != 0:
            kind = row.get("wide_kind", "")
            detail = f"Ampliada ({'positiva' if row.get('wide_signal', 0) > 0 else 'negativa'}): "
        else:
            kind = row.get("strong_kind", "")
            detail = f"Fuerte ({'positiva' if row.get('strong_signal', 0) > 0 else 'negativa'}): "
        lines.append("-" * 78)
        lines.append(f"{row['et']} ET  ({row['utc']}) | {kind}")
        lines.append(
            f"SP Return: {row['sp_return']:+.6f} | SP Z: {row['sp_z']:+.2f} | "
            f"NQ Return: {row['nq_return']:+.6f} | NQ Z: {row['nq_z']:+.2f}"
        )
        if detail:
            lines.append(
                detail
                + f"Z robusta SP {row['sp_rz']:+.2f} / NQ {row['nq_rz']:+.2f} | "
                f"rango SP {row['sp_range_ratio']:.2f}x / NQ {row['nq_range_ratio']:.2f}x"
            )
    if last > 0 and len(signals) > len(shown):
        lines.append("-" * 78)
        lines.append(
            f"(solo las ultimas {len(shown)} de {len(signals)} senales: "
            f"{len(core)} base + {len(extended)} extendidas + {len(wide)} ampliadas + {len(strong)} fuertes)"
        )
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Programa
# --------------------------------------------------------------------------- #

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Detector de anomalias estadisticas simultaneas MES / MNQ (S&P 500 / Nasdaq 100, 5m). "
        "Actualiza signals/signals.csv, signals/signals.json, signals/report.txt y signals/atas_senales.txt."
    )
    parser.add_argument("--sp", default=DEFAULT_SYMBOLS["SP"], help="simbolo S&P 500 (por defecto MES=F)")
    parser.add_argument("--nq", default=DEFAULT_SYMBOLS["NQ"], help="simbolo Nasdaq 100 (por defecto MNQ=F)")
    parser.add_argument("--interval", default=DEFAULT_INTERVAL, help="intervalo de vela (por defecto 5m)")
    parser.add_argument("--session", default=DEFAULT_SESSION, choices=SESSIONS,
                        help="rth = sesion regular 09:30-16:00 ET (por defecto); all = 24 horas")
    parser.add_argument("--range", default=DEFAULT_RANGE, dest="range_", help="rango Yahoo (por defecto 60d)")
    parser.add_argument("--window", type=int, default=DEFAULT_WINDOW, help="ventana de Z (por defecto 20)")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD, help="umbral sigma (por defecto 3.0)")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="carpeta de salida")
    parser.add_argument("--last", type=int, default=DEFAULT_LAST, help="senales a mostrar en el informe (por defecto 10)")
    parser.add_argument("--sin-extendidas", dest="extended", action="store_false", default=DEFAULT_EXTENDED,
                        help="desactiva las senales extendidas y ampliadas; deja solo la logica base del video")
    parser.add_argument("--quiet", action="store_true", help="no imprimir el informe")
    return parser.parse_args(argv)


def run(args: argparse.Namespace, now_epoch: int | None = None) -> dict:
    if args.window < 2:
        raise DetectorError("--window debe ser >= 2")
    if not (0 < args.threshold < 100):
        raise DetectorError("--threshold debe estar entre 0 y 100")

    bar_seconds = interval_to_seconds(args.interval)
    sp_bars = fetch_bars(args.sp, args.interval, args.range_)
    nq_bars = fetch_bars(args.nq, args.interval, args.range_)

    if now_epoch is None:
        now_epoch = int(time.time())
    sp_bars, sp_dropped = filter_complete_bars(sp_bars, bar_seconds, now_epoch)
    nq_bars, nq_dropped = filter_complete_bars(nq_bars, bar_seconds, now_epoch)
    sp_bars, sp_session_dropped = filter_session(sp_bars, args.session)
    nq_bars, nq_session_dropped = filter_session(nq_bars, args.session)
    if not sp_bars or not nq_bars:
        raise DetectorError("No hay velas cerradas suficientes: todos los datos recibidos estan sin cerrar")

    sp_closes = {stamp: bar["close"] for stamp, bar in sp_bars.items()}
    nq_closes = {stamp: bar["close"] for stamp, bar in nq_bars.items()}
    rows = build_rows(
        sp_closes, nq_closes, args.window, args.threshold, bar_seconds,
        sp_ranges=range_from_bars(sp_bars), nq_ranges=range_from_bars(nq_bars),
        extended=args.extended,
    )

    meta = {
        "version": VERSION,
        "sp_symbol": args.sp,
        "nq_symbol": args.nq,
        "interval": args.interval,
        "range": args.range_,
        "window": args.window,
        "threshold": args.threshold,
        "bar_seconds": bar_seconds,
        "session": args.session,
        "extended": bool(args.extended),
        "extended_params": {
            "robust_threshold": EXT_ROBUST_THRESHOLD,
            "min_sp_return": EXT_MIN_SP_RETURN,
            "min_nq_return": EXT_MIN_NQ_RETURN,
            "range_mult": EXT_RANGE_MULT,
        },
        "wide_params": {
            "hybrid_threshold": WIDE_HYBRID_THRESHOLD,
            "min_sp_return": WIDE_MIN_SP_RETURN,
            "min_nq_return": WIDE_MIN_NQ_RETURN,
            "range_mult": WIDE_RANGE_MULT,
        },
        "strong_params": {
            "hybrid_threshold": STRONG_HYBRID_THRESHOLD,
            "min_sp_return": STRONG_MIN_SP_RETURN,
            "min_nq_return": STRONG_MIN_NQ_RETURN,
            "range_mult": STRONG_RANGE_MULT,
        },
        "incomplete_bars_dropped": sp_dropped + nq_dropped,
        "session_bars_dropped": sp_session_dropped + nq_session_dropped,
        "generated_utc": dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_bar_utc": rows[-1]["utc"],
        "first_bar_utc": rows[0]["utc"],
        "timezone": "ET = America/New_York (UTC-5 invierno, UTC-4 verano)",
        "formula": "r=ln(Ct/Ct-1); z=(r-mean(prev window returns))/stdev_sample(prev window returns); anomaly |z|>=threshold; core signal if both indices anomaly with same sign; extended signal (only without core): same-sign robust z (median, 1.4826*MAD of prev window returns) >=4.0 both, |ret SP|>=0.0025 and |ret NQ|>=0.0035, bar range >=1.5x median of prev 20 ranges both; wide signal (only without core nor extended): per-index max(classic z, robust z) in the direction of the return >=2.8 both, |ret SP|>=0.0025 and |ret NQ|>=0.0035, bar range >=1.5x median both; strong signal (only without core, extended nor wide): same sign, |ret SP|>=0.0035 and |ret NQ|>=0.0050, bar range >=1.5x median both, per-index max(classic z, robust z) in the direction of the return >=1.5 both",
        "source": "Yahoo Finance chart API",
    }

    out_dir = Path(args.out_dir)
    report = render_report(rows, meta, args.last)
    _write_outputs(
        {
            out_dir / "signals.csv": render_csv(rows, meta),
            out_dir / "signals.json": render_json(rows, meta),
            out_dir / "atas_senales.txt": render_atas_payload(rows),
            out_dir / "report.txt": report,
        }
    )

    if not args.quiet:
        print(report, end="")
        print(f"Archivos: {out_dir / 'signals.csv'}")
        print(f"          {out_dir / 'signals.json'}")
        print(f"          {out_dir / 'report.txt'}")
        print(f"          {out_dir / 'atas_senales.txt'}")

    return {"meta": meta, "rows": rows, "report": report, "out_dir": out_dir}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        run(args)
    except DetectorError as exc:
        print(f"ERROR: {exc}", flush=True)
        return 1
    except PermissionError as exc:
        print(f"ERROR: sin permiso de escritura: {exc}", flush=True)
        return 1
    except OSError as exc:
        print(f"ERROR: no se pudieron escribir los archivos de salida: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
