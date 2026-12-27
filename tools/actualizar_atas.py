#!/usr/bin/env python3
"""Actualiza el detector de anomalias y envia sus senales al indicador de ATAS.

Uso:
  python tools/actualizar_atas.py                  # detector + indicador en ATAS
  python tools/actualizar_atas.py --sin-detector   # solo envia; no descarga datos
  python tools/actualizar_atas.py --preparar       # detector + texto para pegar a mano
  python tools/actualizar_atas.py --module <id>    # solo ese grafico (se puede repetir)
  python tools/actualizar_atas.py --todos          # todos los graficos de MES y MNQ abiertos
  python tools/actualizar_atas.py --horas-utc N    # horas a sumar a la hora del grafico para pasar a UTC

Que hace:
  1. Ejecuta detector/anomaly_detector.py (si no se pasa --sin-detector).
     Eso actualiza signals/signals.csv, signals.json, report.txt y atas_senales.txt.
  2. Comprueba que la conexion con IA de ATAS tiene permisos de escritura
     (permisos Code y Modify) y que su carpeta de scripts se puede escribir.
  3. Se conecta al servidor local de ATAS (configuracion en AIConnect.cnf).
  4. Lee la zona horaria de MES/MNQ en ATAS (herramienta timezones_get) y calcula
     cuantas horas hay que sumar a la hora del grafico para obtener UTC. ATAS
     suele mostrar la hora de Mexico (UTC-6); el indicador muestra esa hora y
     la hora ET de la senal para que no haya confusion.
  5. Instala o actualiza el indicador "Anomalias Simultaneas SP/NQ (MNQ)" en los
     graficos de MES y MNQ que ya lo tienen (o en el seleccionado) y les envia
     la lista de senales del detector y ese desfase.
  6. Verifica, leyendo los valores del propio indicador, cuantas senales recibio
     y cuantas quedaron marcadas sobre velas del grafico.

Si ATAS no esta abierto o la conexion falla, el script lo dice y ademas deja
signals/atas_senales.txt listo para pegar a mano en la propiedad
"Senales (datos del detector)" del indicador.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import ctypes.wintypes as win_types
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DETECTOR_DIR = PROJECT_ROOT / "detector"
SIGNALS_DIR = PROJECT_ROOT / "signals"
SCRIPT_SOURCE = PROJECT_ROOT / "indicators" / "atas" / "AnomaliasSimultaneas.cs"
PAYLOAD_FILE = SIGNALS_DIR / "atas_senales.txt"

SCRIPT_NAME = "Anomalias Simultaneas SP/NQ (MNQ)"
SCRIPT_TYPE = "AnomaliasSimultaneas"
MNQ_CODE = "MNQ"
MES_CODE = "MES"
CHART_CODES = (MNQ_CODE, MES_CODE)


class AtasError(Exception):
    """Error controlado de la conexion o de las respuestas de ATAS."""


class AtasPermissionError(AtasError):
    """ATAS no permite escribir (permisos Code/Modify o carpeta de scripts)."""


# --------------------------------------------------------------------------- #
# Detector
# --------------------------------------------------------------------------- #

def run_detector() -> None:
    if str(DETECTOR_DIR) not in sys.path:
        sys.path.insert(0, str(DETECTOR_DIR))
    import anomaly_detector as ad  # noqa: E402

    args = ad.parse_args([])
    ad.run(args)


def read_payload() -> str:
    if not PAYLOAD_FILE.exists():
        raise AtasError(
            f"No existe {PAYLOAD_FILE}. Ejecuta primero: python detector/anomaly_detector.py"
        )
    payload = PAYLOAD_FILE.read_text(encoding="utf-8").strip()
    if not payload:
        raise AtasError("El detector no encontro ninguna senal simultanea en el rango descargado.")
    return payload


def count_payload_signals(payload: str) -> int:
    return len([p for p in payload.split(";") if p.strip()])


# --------------------------------------------------------------------------- #
# Conexion con ATAS (MCP local)
# --------------------------------------------------------------------------- #

def find_config() -> Path:
    candidates = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "ATAS X" / "AIConnect.cnf")
        candidates.append(Path(appdata) / "ATAS" / "AIConnect.cnf")
    candidates.append(Path.home() / "AppData" / "Roaming" / "ATAS X" / "AIConnect.cnf")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise AtasError(
        "No se encontro AIConnect.cnf de ATAS. Abre ATAS y activa la conexion con IA, "
        "o usa --preparar para actualizar el indicador a mano."
    )


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", win_types.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def decode_token(raw: str) -> str:
    """ATAS guarda el token cifrado con DPAPI (Windows). Si ya es texto plano, se usa tal cual."""
    token = raw.strip()
    if len(token) == 64 and all(c in "0123456789abcdefABCDEF" for c in token):
        return token

    if os.name != "nt":
        raise AtasError("El token de ATAS esta cifrado y solo se puede descifrar en Windows.")

    try:
        blob = base64.b64decode(token, validate=False)
    except ValueError as exc:
        raise AtasError("El token de AIConnect.cnf no tiene un formato valido.") from exc

    buffer = ctypes.create_string_buffer(blob, len(blob))
    data_in = _DataBlob(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    data_out = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(data_in), None, None, None, None, 0, ctypes.byref(data_out)
    )
    if not ok:
        raise AtasError(f"No se pudo descifrar el token de ATAS (error {ctypes.GetLastError()}).")
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData).decode("utf-8").strip()
    finally:
        kernel32.LocalFree(data_out.pbData)


class AtasClient:
    def __init__(self, timeout: float = 120.0) -> None:
        config_path = find_config()
        try:
            config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise AtasError(f"No se pudo leer {config_path}: {exc}") from exc

        port, raw_token = validate_atas_config(config, config_path)
        check_scripts_dir_writable(config_path.parent / "Scripts")
        token = decode_token(raw_token)

        self.url = f"http://127.0.0.1:{port}/mcp"
        self.token = token
        self.timeout = timeout
        self.session_id: str | None = None

        reply = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "actualizar_atas", "version": "1.0"},
                },
            }
        )
        if "error" in reply:
            raise AtasError(f"ATAS rechazo la conexion: {reply['error']}")
        self._rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _rpc(self, payload: dict) -> dict:
        headers = {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = urllib.request.Request(
            self.url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self.session_id = session
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise AtasError(f"ATAS respondio HTTP {exc.code}. Abre ATAS y vuelve a intentarlo.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AtasError(f"No se pudo conectar con ATAS: {exc}") from exc

        events = [line[6:] for line in body.splitlines() if line.startswith("data: ")]
        if not events:
            if not body.strip():
                return {}
            try:
                return json.loads(body)
            except ValueError as exc:
                raise AtasError("Respuesta no valida de ATAS.") from exc
        return json.loads(events[-1])

    def call(self, name: str, arguments: dict | None = None):
        reply = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            }
        )
        if "error" in reply:
            raise AtasError(f"ATAS rechazo '{name}': {reply['error']}")

        result = reply.get("result") or {}
        texts = []
        for part in result.get("content") or []:
            if part.get("type") == "text":
                texts.append(part.get("text") or "")
        text = "\n".join(texts)
        if result.get("isError"):
            raise AtasError(f"'{name}' devolvio error: {text[:400]}")

        try:
            return json.loads(text) if text.strip() else {}
        except ValueError:
            return text


# --------------------------------------------------------------------------- #
# Indicador en ATAS
# --------------------------------------------------------------------------- #

def ensure_script(client: AtasClient, source: str, refresh_source: bool) -> str:
    listing = client.call("scripts_list")
    if isinstance(listing, dict):
        scripts = listing.get("items") or listing.get("scripts") or []
    else:
        scripts = listing or []
    existing = None
    for script in scripts:
        if isinstance(script, dict) and script.get("name") == SCRIPT_NAME:
            existing = script
            break

    if existing is None:
        created = client.call(
            "scripts_create", {"name": SCRIPT_NAME, "source": source, "kind": "CSharp", "compile": True}
        )
        script = (created or {}).get("script") or {}
        if not created.get("compiled"):
            raise AtasError(f"El indicador no compilo: {created.get('diagnostics')}")
        return script["scriptId"]

    script_id = existing["scriptId"]
    if refresh_source:
        current = client.call("scripts_get_source", {"scriptId": script_id})
        current_source = current.get("source") if isinstance(current, dict) else None
        if current_source != source:
            updated = client.call(
                "scripts_update_source", {"scriptId": script_id, "source": source, "compile": True}
            )
            if not updated.get("compiled"):
                raise AtasError(f"El indicador no compilo al actualizarse: {updated.get('diagnostics')}")
    return script_id


def is_anomaly_chart(module: dict) -> bool:
    """True si el modulo es un grafico de MES o MNQ (por instrumento o por titulo)."""
    if (module.get("type") or module.get("typeKey")) != "Chart":
        return False
    instrument = module.get("instrument") or {}
    code = (instrument.get("code") or "").strip().upper()
    if code in CHART_CODES:
        return True
    title = (module.get("title") or "").strip().upper()
    return any(title == chart_code or title.startswith(chart_code + " ") for chart_code in CHART_CODES)


def anomaly_chart_modules(client: AtasClient, wanted: list[str] | None, all_charts: bool) -> list[str]:
    """Graficos de MES/MNQ que se deben actualizar.

    Si hay graficos con el indicador, actualiza todos ellos (sean MES o MNQ).
    Si ninguno lo tiene, usa el grafico seleccionado o el primero, salvo que
    `all_charts` sea True: en ese caso usa todos los graficos de MES/MNQ.
    """
    overview = client.call("workspace_get_overview")
    modules = overview.get("modules") or []
    chart_ids = [m["id"] for m in modules if is_anomaly_chart(m)]
    if wanted:
        return [m for m in wanted if m in chart_ids]
    if not chart_ids:
        # ATAS puede tardar unos segundos en cargar los instrumentos al abrirse.
        time.sleep(3)
        overview = client.call("workspace_get_overview")
        modules = overview.get("modules") or []
        chart_ids = [m["id"] for m in modules if is_anomaly_chart(m)]
    if not chart_ids:
        raise AtasError("No hay ningun grafico de MES o MNQ abierto en ATAS.")

    charts_with_indicator = []
    for module_id in chart_ids:
        details = client.call("module_get_details", {"moduleId": module_id})
        for ind in details.get("indicators") or []:
            if ind.get("type") == SCRIPT_TYPE or ind.get("scriptName") == SCRIPT_NAME:
                charts_with_indicator.append(module_id)
                break
    if charts_with_indicator:
        return charts_with_indicator
    if all_charts:
        return chart_ids

    selected = overview.get("selectedModuleId")
    if selected in chart_ids:
        return [selected]
    return [chart_ids[0]]


def parse_offset_minutes(value) -> int | None:
    """Convierte un desfase UTC a minutos: -300, "UTC-5", "-05:00", "UTC" -> 0."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().upper().replace(" ", "")
    if not text:
        return None
    if text in ("UTC", "GMT", "Z"):
        return 0
    for prefix in ("UTC", "GMT"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    if text in ("", "Z"):
        return 0
    if text[0] not in "+-":
        return None
    sign = 1 if text[0] == "+" else -1
    body = text[1:]
    hours_text, separator, minutes_text = body.partition(":")
    if not hours_text.isdigit():
        return None
    if separator:
        if not minutes_text.isdigit() or len(minutes_text) != 2:
            return None
        extra_minutes = int(minutes_text)
    else:
        extra_minutes = 0
    return sign * (int(hours_text) * 60 + extra_minutes)


def _item_offset_minutes(item) -> int | None:
    if not isinstance(item, dict):
        return None
    for key in ("offsetMinutes", "offset_minutes", "utcOffsetMinutes"):
        if key in item and not isinstance(item[key], bool):
            try:
                return int(item[key])
            except (TypeError, ValueError):
                pass
    for key in ("offset", "utcOffset"):
        if key in item:
            minutes = parse_offset_minutes(item[key])
            if minutes is not None:
                return minutes
    return None


def _item_code(item) -> str:
    if not isinstance(item, dict):
        return ""
    for key in ("instrument", "exchange", "code", "name", "instrumentCode", "exchangeCode"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().upper()
    return ""


def _minutes_to_shift_hours(offset_minutes: int) -> int | None:
    """offset UTC (minutos) -> horas a sumar a la hora del grafico para obtener UTC."""
    if offset_minutes % 60 != 0:
        return None
    return -(offset_minutes // 60)


def chart_utc_shift_from_timezones(
    info, instrument_code: str = MNQ_CODE, exchange_code: str = "CME"
) -> int | None:
    """Horas a sumar a la hora del grafico para obtener UTC, segun timezones_get de ATAS.

    ATAS muestra la hora con un desfase fijo por bolsa (CME) y por clase de
    instrumento (MNQ@CME). Si hay desfase del instrumento, manda sobre el de la
    bolsa. Devuelve None si no hay datos o si el desfase no es de horas enteras.
    """
    if not isinstance(info, dict):
        return None
    wanted_instrument = instrument_code.upper()
    wanted_exchange = exchange_code.upper()

    instruments = info.get("instruments") or []
    if isinstance(instruments, dict):
        instruments = list(instruments.values())
    for item in instruments:
        code = _item_code(item)
        if code.split("@")[0] == wanted_instrument or code.startswith(wanted_instrument + "@"):
            minutes = _item_offset_minutes(item)
            if minutes is not None:
                return _minutes_to_shift_hours(minutes)

    exchanges = info.get("exchanges") or []
    if isinstance(exchanges, dict):
        exchanges = list(exchanges.values())
    for item in exchanges:
        if _item_code(item) == wanted_exchange:
            minutes = _item_offset_minutes(item)
            if minutes is not None:
                return _minutes_to_shift_hours(minutes)

    if info.get("autoDetect"):
        minutes = None
        if "localOffsetMinutes" in info:
            try:
                minutes = int(info["localOffsetMinutes"])
            except (TypeError, ValueError):
                minutes = None
        if minutes is None:
            minutes = parse_offset_minutes(info.get("localOffset"))
        if minutes is not None:
            return _minutes_to_shift_hours(minutes)
    return None


def validate_atas_config(config: dict, config_path: Path) -> tuple[int, str]:
    """Valida AIConnect.cnf y devuelve (puerto, token cifrado)."""
    if not isinstance(config, dict):
        raise AtasError(f"No se pudo leer {config_path}: el contenido no es JSON valido.")
    if not config.get("IsEnabled"):
        raise AtasError(
            "La conexion con IA de ATAS esta desactivada en AIConnect.cnf. "
            "Activala en ATAS y vuelve a ejecutar el script."
        )
    port = int(config.get("Port") or 0)
    raw_token = str(config.get("Token") or "")
    if port <= 0 or not raw_token:
        raise AtasError("AIConnect.cnf no tiene puerto o token validos.")

    denied = []
    if config.get("AllowCode") is False:
        denied.append("Code (crear o modificar indicadores)")
    if config.get("AllowModify") is False:
        denied.append("Modify (modificar el grafico)")
    if denied:
        raise AtasPermissionError(
            "ATAS no tiene permiso de escritura para la conexion con IA: faltan los permisos "
            + ", ".join(denied)
            + f". Abre ATAS, activa esos permisos en la conexion con IA ({config_path.name}) "
            "y vuelve a ejecutar el script."
        )
    return port, raw_token


def check_scripts_dir_writable(scripts_dir: Path) -> None:
    """Avisa con un error claro si ATAS no puede escribir en su carpeta de scripts."""
    if not scripts_dir.is_dir():
        if scripts_dir.exists():
            raise AtasPermissionError(
                f"ATAS no tiene permiso de escritura: {scripts_dir} no es una carpeta valida."
            )
        raise AtasPermissionError(
            f"ATAS no tiene su carpeta de scripts en {scripts_dir}. "
            "Abre ATAS una vez o revisa la instalacion."
        )
    probe = scripts_dir / f".actualizar_atas_{os.getpid()}.tmp"
    try:
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("ok")
    except OSError as exc:
        raise AtasPermissionError(
            f"ATAS no tiene permiso de escritura en su carpeta de scripts: {scripts_dir} ({exc}). "
            "Ejecuta ATAS como administrador o revisa los permisos de esa carpeta."
        ) from exc
    finally:
        try:
            probe.unlink()
        except OSError:
            pass


def detect_chart_utc_shift(client: AtasClient) -> int | None:
    """Lee la zona horaria de MNQ en ATAS (timezones_get) y devuelve las horas hasta UTC."""
    for arguments in ({"query": MNQ_CODE}, {}):
        try:
            info = client.call("timezones_get", arguments)
        except AtasError:
            continue
        shift = chart_utc_shift_from_timezones(info)
        if shift is not None:
            return shift
    return None


def _find_indicator(client: AtasClient, module_id: str) -> dict | None:
    details = client.call("module_get_details", {"moduleId": module_id})
    for ind in details.get("indicators") or []:
        if ind.get("type") == SCRIPT_TYPE or ind.get("scriptName") == SCRIPT_NAME:
            return ind
    return None


def update_chart(
    client: AtasClient,
    module_id: str,
    script_id: str,
    payload: str,
    utc_shift_hours: int | None = None,
    expected_signals: int | None = None,
) -> dict:
    settings = {"Senales": payload}
    if utc_shift_hours is not None:
        settings["UtcShiftHours"] = int(utc_shift_hours)

    indicator = _find_indicator(client, module_id)
    if indicator is not None:
        # Actualiza el indicador que ya esta en el grafico sin quitarlo: asi
        # conserva su sitio y su estado si el grafico se cierra o se guarda.
        try:
            client.call(
                "settings_patch",
                {
                    "scope": "indicator",
                    "moduleId": module_id,
                    "indicatorId": indicator["id"],
                    "changes": settings,
                },
            )
        except AtasError:
            client.call("indicators_remove", {"moduleId": module_id, "indicatorId": indicator["id"]})
            indicator = None
    if indicator is None:
        client.call(
            "scripts_add_to_chart",
            {"moduleId": module_id, "scriptId": script_id, "panel": "main", "settings": settings},
        )
        indicator = _find_indicator(client, module_id)
    if indicator is None:
        raise AtasError("El indicador no aparece en el grafico despues de anadirlo.")

    values = client.call(
        "indicators_get_values", {"moduleId": module_id, "indicatorId": indicator["id"], "count": 1}
    )
    bars = values.get("bars") or []
    last = bars[-1] if bars else {}
    info = {
        "moduleId": module_id,
        "indicatorId": indicator["id"],
        "recibidas": last.get("Senales recibidas"),
        "marcadas": last.get("Senales marcadas"),
    }
    if expected_signals is not None and info["recibidas"] is not None:
        if int(info["recibidas"]) != expected_signals:
            raise AtasError(
                f"ATAS recibio {info['recibidas']} senales, pero el detector genero "
                f"{expected_signals}. Vuelve a ejecutar el script."
            )
    return info


# --------------------------------------------------------------------------- #
# Programa
# --------------------------------------------------------------------------- #

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ejecuta el detector y envia sus senales al indicador de ATAS en los graficos de MES y MNQ."
    )
    parser.add_argument("--sin-detector", action="store_true", help="no descarga datos; usa signals/atas_senales.txt")
    parser.add_argument("--preparar", action="store_true", help="solo detector + texto para pegar a mano")
    parser.add_argument("--module", action="append", default=[], help="moduleId de un grafico concreto (repetible)")
    parser.add_argument("--todos", action="store_true", help="actualiza todos los graficos de MES y MNQ abiertos")
    parser.add_argument("--no-actualizar-codigo", action="store_true", help="no reenvia el codigo del indicador")
    parser.add_argument("--horas-utc", type=int, default=None,
                        help="horas a sumar a la hora del grafico para pasar a UTC (por defecto se lee de ATAS)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        if not args.sin_detector:
            print("1) Ejecutando detector...")
            run_detector()
        else:
            print("1) Omitiendo detector (--sin-detector).")

        payload = read_payload()
        total = count_payload_signals(payload)
        print(f"   Senales en signals/atas_senales.txt: {total}")
    except (AtasError, Exception) as exc:  # noqa: BLE001 - se informa el error y se sale
        print(f"ERROR: {exc}")
        return 1

    if args.preparar:
        print("")
        print("Modo manual:")
        print(f"  1. Abre signals/atas_senales.txt")
        print(f"  2. Copia todo su contenido")
        print(f"  3. En ATAS, abre los ajustes del indicador '{SCRIPT_NAME}'")
        print(f"  4. Pega el texto en 'Senales (datos del detector)' y pulsa Aplicar")
        return 0

    try:
        source = SCRIPT_SOURCE.read_text(encoding="utf-8")
        client = AtasClient()
        print("2) Conectado con ATAS.")

        script_id = ensure_script(client, source, refresh_source=not args.no_actualizar_codigo)
        print(f"   Indicador en la libreria de ATAS: {script_id}")

        modules = anomaly_chart_modules(client, args.module or None, args.todos)
        if not modules:
            raise AtasError("Los graficos indicados no son graficos de MES o MNQ abiertos.")

        if args.horas_utc is not None:
            shift: int | None = args.horas_utc
            print(f"   Horas a sumar para pasar a UTC: {shift:+d} (indicadas con --horas-utc)")
        else:
            shift = detect_chart_utc_shift(client)
            if shift is None:
                print("   AVISO: no se pudo leer la zona horaria de MES/MNQ en ATAS (timezones_get).")
                print("          El indicador usara 'Horas a sumar para pasar a UTC' = 0.")
                print("          Si tu grafico no usa hora UTC, ejecuta: python tools/actualizar_atas.py --horas-utc N")
            else:
                print(f"   Zona horaria de ATAS para MES/MNQ: horas a sumar para pasar a UTC = {shift:+d}")

        print("3) Actualizando graficos:")
        for module_id in modules:
            info = update_chart(client, module_id, script_id, payload, shift, expected_signals=total)
            print(
                f"   - {module_id}: recibidas={info['recibidas']} marcadas={info['marcadas']}"
            )
    except AtasError as exc:
        print(f"ERROR: {exc}")
        if isinstance(exc, AtasPermissionError):
            print("")
            print("ATAS no permite escribir. Activa los permisos Code y Modify de la conexion con IA")
            print("o revisa los permisos de la carpeta de scripts de ATAS.")
        print("")
        print("No se actualizo el indicador en ATAS. El detector ya dejo los datos listos.")
        print("Para hacerlo a mano:")
        print(f"  1. Abre {PAYLOAD_FILE}")
        print(f"  2. Copia todo su contenido")
        print(f"  3. En ATAS, ajustes del indicador '{SCRIPT_NAME}'")
        print(f"  4. Pega el texto en 'Senales (datos del detector)' y pulsa Aplicar")
        return 1

    print("4) Listo. El indicador ya muestra las senales del detector en los graficos de MES y MNQ.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
