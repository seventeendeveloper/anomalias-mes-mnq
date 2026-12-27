#!/usr/bin/env python3
"""Actualizacion automatica de las senales, la grafica y el indicador de ATAS.

Un ciclo:
  1. Ejecuta el detector (MES / MNQ, velas de 5 min cerradas).
  2. Regenera la grafica blanca de anomalias.
  3. Envia las senales al indicador de ATAS (si ATAS esta abierto).

Uso:
  python tools/auto_actualizar.py --una-vez          # un ciclo sin abrir el navegador (tarea programada)
  python tools/auto_actualizar.py --una-vez --abrir  # un ciclo y abre la grafica en el navegador
  python tools/auto_actualizar.py --intervalo 300    # un ciclo cada 5 minutos hasta Ctrl+C

Si ATAS esta cerrado, el detector y la grafica se actualizan igual. El error de
ATAS se muestra en el registro y el siguiente ciclo lo vuelve a intentar.
La tarea programada no abre el navegador cada 5 minutos; usa --abrir o el
comando `python tools\graficar_anomalias.py` para ver la grafica.
"""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def run_step(script: str, args: list[str]) -> int:
    cmd = [sys.executable, str(PROJECT_ROOT / script), *args]
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    return result.returncode


def update_once(open_chart: bool = False) -> int:
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] Actualizando anomalias MES / MNQ...", flush=True)

    if run_step("detector/anomaly_detector.py", ["--quiet"]) != 0:
        print("ERROR: el detector fallo. No se actualiza la grafica ni ATAS.", flush=True)
        return 1
    chart_args = [] if open_chart else ["--no-abrir"]
    if run_step("tools/graficar_anomalias.py", chart_args) != 0:
        print("ERROR: la grafica fallo. No se actualiza ATAS.", flush=True)
        return 1

    atas_code = run_step("tools/actualizar_atas.py", ["--sin-detector"])
    if atas_code != 0:
        print("AVISO: no se pudo actualizar ATAS (esta abierto y con permisos?).", flush=True)
        return 0
    print("Ciclo terminado.", flush=True)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Actualiza detector, grafica e indicador de ATAS cada cierto tiempo."
    )
    parser.add_argument("--una-vez", action="store_true", help="ejecuta un solo ciclo y termina")
    parser.add_argument("--intervalo", type=int, default=300, help="segundos entre ciclos (por defecto 300)")
    parser.add_argument("--abrir", action="store_true", help="abre la grafica en el navegador al terminar cada ciclo")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.intervalo < 30:
        print("ERROR: --intervalo debe ser >= 30 segundos.", flush=True)
        return 1

    if args.una_vez:
        return update_once(open_chart=args.abrir)

    print(f"Actualizacion automatica cada {args.intervalo} s. Pulsa Ctrl+C para salir.", flush=True)
    try:
        while True:
            update_once(open_chart=args.abrir)
            time.sleep(args.intervalo)
    except KeyboardInterrupt:
        print("Actualizacion automatica detenida.", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
