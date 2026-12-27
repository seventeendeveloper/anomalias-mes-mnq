# Anomalias estadisticas simultaneas MES / MNQ (S&P 500 / Nasdaq 100)

Detector de anomalias basado en la logica de los videos de @tradingstraty. Usa
los futuros **MES** (Micro E-mini S&P 500) y **MNQ** (Micro E-mini Nasdaq 100),
los mismos instrumentos del grafico de ATAS. El detector calcula las senales; la
grafica blanca y el indicador de ATAS solo pintan lo que el detector encuentra:
no calculan ni inventan senales por su cuenta.

La logica completa y su verificacion contra el video estan en `docs/spec.md`.

Version 1.5.0: la senal base del video no cambia. Se agregaron tres capas para
cazar mas movimientos simultaneos sin marcar micro-movimientos: **senal
extendida** (triangulo hueco, confianza alta), **senal ampliada** (rombo hueco,
confianza media) y **senal fuerte** (cuadrado hueco: movimiento grande en un dia
volatil). El backtest y sus resultados estan en la seccion 2.1 y en
`signals/backtest.json`. La grafica es interactiva (zoom y cursor con datos) y
lleva la marca "seventeen".

## 0. Version 1.5.0 y descarga

Este repositorio corresponde a la **version 1.5.0**, que incluye la senal fuerte
(cuadrado hueco en la grafica y flechas naranja/rosa en ATAS).

Repositorio oficial (version 1.5.0):
https://github.com/cuentadetredingview-spec/anomalias-mes-mnq

- Con git: `git clone https://github.com/cuentadetredingview-spec/anomalias-mes-mnq.git`
- Sin git: abre la pagina del repositorio, pulsa el boton verde **Code** y
  luego **Download ZIP**. Descomprime el ZIP en una carpeta.


Los archivos de `signals/` (CSV, JSON, informe y grafica HTML) no se suben al
repositorio porque se generan solos: ejecuta los pasos 4 y 5 de abajo y
apareceran en tu copia. El indicador de ATAS necesita ATAS abierto en tu PC.

## 1. Ejecutar desde CMD en Windows

No hace falta instalar librerias de Python: todo usa la biblioteca estandar.

1. Instala Python 3 para Windows desde python.org y marca "Add python.exe to PATH".
   Comprueba en CMD que responde: `python --version`.
2. Abre CMD: tecla Windows, escribe `cmd` y pulsa Enter.
3. Entra en la carpeta del proyecto:

```
cd /d "C:\ruta\donde\descomprimas\anomalias-mes-mnq"
```

   (Usa la carpeta real donde tienes el proyecto.)
4. Descarga datos y actualiza las senales:

```
python detector\anomaly_detector.py
```

5. Dibuja la grafica blanca de anomalias (se abre en el navegador):

```
python tools\graficar_anomalias.py
```

6. Con ATAS abierto, actualiza el indicador de los graficos de MES y MNQ:

```
python tools\actualizar_atas.py
```

Los pasos 4 y 5 tambien valen con barra normal: `python detector/anomaly_detector.py`
y `python tools/graficar_anomalias.py`.

## 2. El detector

```
python detector/anomaly_detector.py
```

- Descarga velas de 5 minutos de `MES=F` y `MNQ=F` desde Yahoo Finance.
- Usa solo la sesion regular de EE. UU. (`--session rth`, por defecto):
  lunes a viernes, 09:30 a 16:00 hora del Este (ET). Con `--session all` usa
  las 24 horas.
- Descarta las velas que aun no han cerrado.
- Si falta una vela dentro del dia, no calcula retorno para esa vela: no
  rellena huecos ni inventa precios. El hueco nocturno de las 09:30 ET si se
  usa como retorno, igual que en el video.
- Calcula el retorno logaritmico, el Z-score contra los 20 retornos anteriores
  y las bandas `media +- 3 sigma` de la ventana anterior (el canal de la grafica).
- Marca senal base cuando ambos indices superan +3 sigma (positiva) o -3 sigma
  (negativa) en la misma vela. Esta senal no cambio.
- Marca senal extendida (EXT, solo si no hay senal base) cuando se cumplen las
  cuatro condiciones juntas: Z robusta (mediana y MAD de los 20 retornos
  previos) >= 4.0 en ambos indices con el mismo signo; |retorno SP| >= 0.25 % y
  |retorno NQ| >= 0.35 %; rango de la vela (maximo - minimo) >= 1.5 veces la
  mediana de los 20 rangos previos en ambos indices.
- Marca senal ampliada (WIDE, solo si no hay base ni extendida): en cada indice
  se toma la mayor evidencia entre Z clasica y Z robusta, del mismo signo que
  su retorno; el minimo de los dos indices debe ser >= 2.8. Mismos filtros de
  tamano minimo (0.25 % / 0.35 %) y de rango (>= 1.5x) en ambos indices.
- Marca senal fuerte (STRONG, solo si no hay base, extendida ni ampliada):
  movimiento grande simultaneo con el mismo signo, |retorno SP| >= 0.35 % y
  |retorno NQ| >= 0.50 %; rango de la vela >= 1.5 veces la mediana de los 20
  rangos previos en ambos indices; y en cada indice la mayor evidencia entre
  Z clasica y Z robusta (del mismo signo que su retorno) >= 1.5.
  Jerarquia: CORE > EXT > WIDE > STRONG (una sola senal por vela).
- Si falta maximo o minimo, no se marca EXT, WIDE ni STRONG (no se inventan
  datos). Ver seccion 2.1.
- Antes de escribir, comprueba que cada fila es coherente (velas ordenadas,
  valores finitos, bandas ordenadas, Z y bandera de acuerdo, senal de acuerdo
  con las dos banderas). Si algo no cuadra, sale `ERROR:` y no publica nada.
- La hora ET se calcula con la regla de horario de verano de EE. UU. (UTC-5 en
  invierno, UTC-4 en verano). La hora UTC tambien se guarda.
- Escribe en `signals/` (primero en archivos temporales y luego los sustituye juntos):
  - `signals.csv`: todas las velas analizadas (retorno, Z, bandas `sp_upper`,
    `sp_lower`, `nq_upper`, `nq_lower`, anomalia por indice, senal).
  - `signals.json`: senales y otras anomalias.
  - `report.txt`: informe legible con las ultimas senales.
  - `atas_senales.txt`: lista compacta para el indicador de ATAS.
- Si falla la red, faltan datos o no hay permiso de escritura, muestra `ERROR: ...`
  y no deja archivos a medias.

Opciones utiles:

```
python detector\anomaly_detector.py --help
python detector\anomaly_detector.py --session all        # 24 horas de futuros
python detector\anomaly_detector.py --range 30d          # menos historial
python detector\anomaly_detector.py --threshold 3.5      # otro umbral sigma
python detector\anomaly_detector.py --last 20            # mas senales en el informe
python detector\anomaly_detector.py --sin-extendidas     # solo la logica base del video
```

Pruebas sin red (76):

```
python -m unittest discover -s detector -v
```

## 2.1 Senales extendidas, ampliadas, fuertes y backtest

**Debilidad encontrada:** la Z clasica usa la desviacion tipica de los 20
retornos previos. Cuando ya hubo un pico reciente en esa ventana, la
desviacion queda inflada y oculta el siguiente movimiento fuerte. Ejemplo real:
4 de noviembre de 2026, 09:35 ET, MES +0.40 % y MNQ +0.82 %: la Z clasica dio
+1.37 / +6.85 (solo NQ pasaba de 3), asi que no hubo senal, aunque el rango de
la vela fue 5.7 y 7.5 veces el rango normal.

**Pistas de investigacion y videos (26/12/2026):**

- Video `ZSt8xpx1S` (@tradingstraty): "el mejor indicador es la volatilidad";
  sus entradas llegan tras un pico de volatilidad y los mercados planos
  (media y varianza estables) no dan oportunidad. Modulos que muestra:
  volatilidad a corto plazo y algoritmo de anomalias de rendimiento.
- Video `ZSt8xTo1R`: su indicador marca la senal en la misma vela en que
  aparece la anomalia (8:35 con 8:35, 8:45 con 8:45); no es prediccion, mide
  desequilibrios estadisticos.
- Metodos revisados (ver `docs/spec.md`, seccion 4): Z robusta con mediana y
  MAD (NIST, `1.4826*MAD`, umbral 3.5 como referencia general), Z clasica,
  combinacion de detectores (OR favorece recall, AND favorece precision),
  persistencia de volatilidad intradia (Andersen y Bollerslev 1997), rango
  realizado (Martens y van Dijk 2007), test de saltos Med9 (Khashanah et al.
  2025) y bandas dinamicas sin lookahead (Stubinger y Bredthauer 2017).

**Solucion v1.5.0:** la senal base (CORE) sigue intacta. Se usan tres capas
mas, con datos de velas cerradas y la misma ventana de 20 retornos previos:

| Senal | Condiciones | Confianza |
|---|---|---|
| EXT (extendida) | Z robusta (mediana, `1.4826*MAD`) >= 4.0 en ambos indices con el mismo signo; `|ret SP|` >= 0.25 % y `|ret NQ|` >= 0.35 %; rango >= 1.5x la mediana de 20 rangos previos en ambos | Alta |
| WIDE (ampliada, solo si no hay CORE ni EXT) | En cada indice, la mayor de Z clasica o Z robusta (del mismo signo que su retorno) >= 2.8; mismo tamano minimo (0.25 % / 0.35 %) y rango >= 1.5x en ambos | Media |
| STRONG (fuerte, solo si no hay CORE, EXT ni WIDE) | Movimiento grande simultaneo: mismo signo, `|ret SP|` >= 0.35 % y `|ret NQ|` >= 0.50 %; rango >= 1.5x la mediana de 20 rangos previos en ambos; en cada indice, la mayor de Z clasica o robusta (del mismo signo que su retorno) >= 1.5 | Media |

**Investigacion v1.5.0 (27/12/2026):** se analizaron los 10 movimientos
relevantes que v1.4.0 dejaba pasar en 5m (60 dias). Siete eran velas grandes
(0.36-0.51 % SP y 0.54-0.73 % NQ) con rango 1.5-3.4x, pero con Z clasica y
robusta baja (1.3-2.7) porque la volatilidad reciente estaba alta; la senal
fuerte los recupera todos con 0 senales pequenas. Se probaron y descartaron:
bajar el umbral WIDE a 2.4-2.6 (mas senales, precision 10-17 %), regla
asimetrica (un indice >= 2.8 y el otro >= 1.8; solo 1 senal), impulso de 2
velas acumuladas (solo 1 senal extra sobre la fuerte, no evento), rango >= 1.3x
(anade 3 senales en 5m y 30 en 1h; se dejo 1.5x por consistencia) y tamano
0.30 % / 0.45 % (anade 5 senales que no son eventos). Los umbrales 0.35 % /
0.50 %, 1.5x y 1.5 sigma son redondos y coinciden con los filtros existentes.
Tambien se descartaron por ruido: bajar la Z clasica a 2.5 sola, reglas de 2-3
velas acumuladas, combinar con volumen (Yahoo tiene huecos en futuros) y
umbrales de tamano menores (0.20 % / 0.30 %). La busqueda previa comparo 210
combinaciones en 5m, 15m y 1h, con control de estabilidad en las dos mitades.

**Backtest (datos reales, MES=MES=F y MNQ=MNQ=F, sesion regular):**

```
python tools\backtest_detector.py
```

| Temporalidad | Base (eventos) | Extendidas (eventos) | Ampliadas (eventos) | Fuertes v1.5 (eventos) | Combinada v1.5: senales / eventos / precision / recall |
|---|---|---|---|---|---|
| 5m, 60 dias | 67 (31, 46.3 %) | 9 (6, 66.7 %) | 25 (6, 24.0 %) | 7 (7, 100 %) | 108 / 50 / 46.3 % / 94.3 % |
| 15m, 60 dias | 38 (30, 78.9 %) | 6 (5, 83.3 %) | 15 (9, 60.0 %) | 19 (19, 100 %) | 78 / 63 / 80.8 % / 76.8 % |
| 1h, 730 dias | 104 (103, 99.0 %) | 32 (32, 100 %) | 56 (48, 85.7 %) | 94 (94, 100 %) | 286 / 277 / 96.9 % / 53.0 % |

- Movimiento relevante (evento) = vela con ambos indices en el mismo sentido,
  `|retorno SP|` >= 0.35 % y `|retorno NQ|` >= 0.50 %.
- Movimiento simultaneo real = mismo sentido, `|ret SP|` >= 0.20 % y
  `|ret NQ|` >= 0.30 %. El 100 % de las extendidas, ampliadas y fuertes (5m,
  15m y 1h) cumple ese minimo; en 5m la precision sobre movimientos relevantes
  es 83.3 % en la combinada frente a 73.1 % de la base.
- En 5m la base deja pasar 22 eventos; las extendidas recuperan 6, las
  ampliadas 6 y las fuertes 7 (19 en total). Recall combinado: 58.5 % ->
  94.3 % (v1.4.0 llegaba a 81.1 %). En 15m: 36.6 % -> 76.8 %; en 1h:
  19.7 % -> 53.0 %.
- Precision estricta sobre eventos en 5m: base 46.3 %, combinada 46.3 %
  (v1.4.0: 42.6 %). Sube porque las 7 fuertes son eventos por su tamano
  minimo; su 100 % no es un acierto del filtro sino la definicion de evento,
  asi que el filtro real de la fuerte es rango >= 1.5x y evidencia >= 1.5 sigma.
  No se agregan micro-movimientos (1 pequeno, el mismo de la base).
- Estabilidad: en 5m la mitad 1 da 2 extendidas + 9 ampliadas + 0 fuertes
  (15 de 15 eventos) y la mitad 2 da 7 extendidas + 16 ampliadas + 7 fuertes
  (35 de 38 eventos). Las 7 fuertes caen en la mitad 2 porque en la mitad 1 la
  base y las otras capas ya cubrian todos los eventos. En 15m: 3 y 16 fuertes;
  en 1h: 45 y 49. Ambas mitades mejoran el recall de la base.
- Garantias comprobadas por el backtest: la senal base es identica (`Base sin
  cambios: SI`) y truncar las ultimas 10 velas no cambia ninguna senal anterior
  (`sin repintado: SI`). Las senales se marcan al cierre de la vela anomala
  (retraso 0 velas); no se afirma prediccion.
- Limites: la muestra es corta (60 dias en 5m/15m) y el umbral de "movimiento
  relevante" es una definicion de trabajo. Las ampliadas tienen menor
  precision que la base y se distinguen por rombo; las fuertes son movimientos
  grandes con evidencia estadistica moderada (1.5 sigma), no anomalias de 3
  sigma, y se distinguen por cuadrado.

## 3. La grafica blanca de anomalias

Archivo: `tools/graficar_anomalias.py`. Lee `signals/signals.csv` y crea
`signals/grafico_anomalias.html` (se abre solo en el navegador). Es la misma
grafica que se ve al principio del video:

- Fondo blanco, dos paneles: MES (S&P 500) arriba y MNQ (Nasdaq 100) abajo.
- Linea gris: `Log Return` de cada indice.
- Linea roja discontinua: `+3 Sigma` (borde superior del canal).
- Linea verde discontinua: `-3 Sigma` (borde inferior del canal).
- Triangulo verde: senal base positiva (la anomalia rompe el canal hacia arriba).
- Triangulo rojo: senal base negativa (la anomalia rompe el canal hacia abajo).
- Triangulo hueco (borde del color): senal extendida (no rompe el canal clasico;
  cumple Z robusta, tamano minimo y rango expandido).
- Rombo hueco (borde del color): senal ampliada (mayor de Z clasica o robusta
  >= 2.8, tamano minimo y rango expandido).
- Cuadrado hueco (borde del color): senal fuerte (movimiento grande >= 0.35 % /
  0.50 %, rango >= 1.5x y evidencia >= 1.5 sigma).
- Marca "seventeen" en Arial 7 (esquina superior derecha y marca de agua).
- Interactiva: rueda del raton para zoom, arrastrar para mover, doble clic o
  boton Restablecer para ver todo, botones + / -. Al pasar el cursor sale una
  cruz y un recuadro con la hora ET, el tipo de senal, retorno, Z clasica,
  Z robusta y rango de SP y NQ.
- Arriba de la grafica: lista de las ultimas senales con fecha ET, tipo de anomalia,
  SP Return, SP Z, NQ Return y NQ Z, igual que la salida del video.

Uso:

```
python tools\graficar_anomalias.py                  # ultimos 10 dias
python tools\graficar_anomalias.py --dias 0         # todo el historial descargado
python tools\graficar_anomalias.py --dias 20        # otros dias
python tools\graficar_anomalias.py --ultimas 5      # senales en la cabecera
python tools\graficar_anomalias.py --no-abrir       # no abrir el navegador
```

Si `signals.csv` es de una version anterior y no tiene las columnas de las bandas,
el script lo dice con un error claro: vuelve a ejecutar el detector.

Pruebas sin red de las herramientas (57):

```
python -m unittest discover -s tools -v
```

## 4. Actualizar el indicador en ATAS (actualizacion manual)

### Como activar la actualizacion manual

1. Abre ATAS.
2. Activa la conexion con IA de ATAS. ATAS guarda su configuracion en
   `%APPDATA%\ATAS X\AIConnect.cnf`. Debe tener `"IsEnabled": true` y, para que el
   script pueda escribir, los permisos `"AllowModify": true` y `"AllowCode": true`.
   El script lo comprueba antes de conectar.
3. En CMD, dentro de la carpeta del proyecto, ejecuta:

```
python tools\actualizar_atas.py
```

Que hace:

1. Ejecuta el detector (datos frescos de MES/MNQ).
2. Comprueba los permisos de escritura de ATAS (`AllowCode`, `AllowModify`) y que
   su carpeta `Scripts` se puede escribir. Si falta algo, avisa y no sigue.
3. Se conecta al servidor local de ATAS (lee puerto y token de `AIConnect.cnf`).
4. Lee la zona horaria de MES/MNQ en ATAS (ajuste "Time zones", herramienta
   `timezones_get`) y calcula las horas que hay que sumar a la hora del grafico
   para obtener UTC. Ese dato sirve para mostrar en el panel la hora local del
   grafico (por ejemplo Mexico, UTC-6). La flecha se coloca por la hora UTC de
   la vela, que es la misma que usa el detector.
5. Instala o actualiza el indicador `Anomalias Simultaneas SP/NQ (MNQ)` en todos
   los graficos de MES y MNQ que ya lo tienen (sean de 1m, 5m, etc.), o en el
   grafico seleccionado si ninguno lo tiene, y les envia la lista de senales y
   el desfase horario.
6. Comprueba, leyendo los valores del propio indicador, cuantas senales recibio y
   cuantas quedaron marcadas en velas del grafico. Si ATAS recibio una cantidad
   distinta de la que genero el detector, muestra un error.

Ejemplo real:

```
   - fd2a737889214cb7934bfca9237a5aaf: recibidas=107.0 marcadas=76.0

(Ese ejemplo es del 27/12/2026 con v1.5.0 y el grafico abierto: 107 recibidas
= 69 base + 8 extendidas + 22 ampliadas + 8 fuertes.)
```

Opciones:

```
python tools\actualizar_atas.py --sin-detector     # solo reenvia; no descarga datos
python tools\actualizar_atas.py --preparar         # detector + pasos para pegar a mano
python tools\actualizar_atas.py --horas-utc N      # fija a mano las horas hasta UTC
python tools\actualizar_atas.py --module <id>      # solo ese grafico
python tools\actualizar_atas.py --todos            # todos los graficos de MES y MNQ abiertos
python tools\actualizar_atas.py --no-actualizar-codigo
```

Si la deteccion automatica de la zona horaria falla, el script muestra un AVISO y
deja `Horas a sumar para pasar a UTC` en 0. Si tu grafico no usa UTC, ejecuta con
`--horas-utc N` (por ejemplo `--horas-utc 6` si el grafico muestra UTC-6). Vuelve a
ejecutar el script si cambias la zona horaria en ATAS.

### Hora en el grafico y en el panel

Ejemplo real de la senal del 23 de diciembre de 2026:

| Lugar | Hora |
|---|---|
| Detector y vela de ATAS (UTC) | 14:40 UTC |
| Panel del indicador (ET, Nueva York) | 09:40 ET |
| Eje del grafico de ATAS (Mexico, UTC-6) | 08:40 |

El panel muestra las dos horas: la del grafico y la ET. Antes la flecha se
colocaba con el desfase sumado dos veces y caia a las 02:40; ya esta corregido.

### Actualizacion manual sin conexion con ATAS

Si `actualizar_atas.py` no puede conectar o ATAS no tiene permiso de escritura:

1. Ejecuta `python tools\actualizar_atas.py --preparar` (o solo el detector).
2. Abre `signals\atas_senales.txt` y copia todo su contenido.
3. En ATAS, abre los ajustes del indicador `Anomalias Simultaneas SP/NQ (MNQ)`.
4. Pega el texto en `Senales (datos del detector)` y pulsa Aplicar.
5. Si tu grafico no usa hora UTC, pon en `Horas a sumar para pasar a UTC`: 0 para
   UTC, 6 si el grafico muestra UTC-6, etc. Es solo para el texto del panel.

## 5. Actualizacion automatica

`tools\auto_actualizar.cmd` ejecuta un ciclo completo: detector, grafica y envio
a ATAS. Si ATAS esta cerrado, deja el detector y la grafica actualizados y avisa;
el siguiente ciclo lo reintenta. La tarea programada **no abre el navegador**
(seria una pestana nueva cada 5 minutos): la grafica se actualiza en
`signals\grafico_anomalias.html`.

Para ver la grafica a mano:

```
cd /d "C:\ruta\donde\descomprimas\anomalias-mes-mnq"
python tools\auto_actualizar.py --una-vez --abrir
```

o directamente (solo abre la grafica ya generada, mas rapido):

```
python tools\graficar_anomalias.py
```

`tools\auto_actualizar.cmd abrir` hace lo mismo desde el lanzador.

### Opcion A: cada 5 minutos con el Programador de tareas de Windows

Abre CMD como administrador y pega estas lineas (crea la tarea):

```
cd /d "C:\ruta\donde\descomprimas\anomalias-mes-mnq"
schtasks /Create /TN "Anomalias ATAS" /TR "C:\ruta\donde\descomprimas\anomalias-mes-mnq\tools\auto_actualizar.cmd" /SC MINUTE /MO 5 /F
```

Comandos utiles:

```
schtasks /Run /TN "Anomalias ATAS"      # ejecutar ahora una vez
schtasks /Query /TN "Anomalias ATAS"    # ver estado
schtasks /Delete /TN "Anomalias ATAS" /F  # desactivar la actualizacion automatica
```

La tarea corre con tu usuario y solo actualiza ATAS si ATAS esta abierto y con
permisos. Para ver un ciclo a mano con su registro:

```
cd /d "C:\ruta\donde\descomprimas\anomalias-mes-mnq"
python tools\auto_actualizar.py --una-vez > signals\auto.log 2>&1
type signals\auto.log
```

### Opcion B: dejar una ventana abierta

En CMD, dentro de la carpeta del proyecto:

```
python tools\auto_actualizar.py --intervalo 300
```

Se actualiza cada 5 minutos hasta que pulses Ctrl+C.

## 6. El indicador de ATAS

Archivo: `indicators/atas/AnomaliasSimultaneas.cs` (C# para ATAS Script Lab).
Se instala solo con `tools/actualizar_atas.py`; tambien se puede crear a mano en
Script Lab con ese codigo. Conserva el nombre `Anomalias Simultaneas SP/NQ (MNQ)`
en ATAS para no perder los graficos que ya lo tienen agregado; funciona igual en
MES y en MNQ.

En los graficos de MES y MNQ (el detector usa MES y MNQ; el indicador sirve en
los dos):

- Flecha verde debajo de la vela: `ANOMALIA POSITIVA SIMULTANEA` (sesgo compra).
- Flecha roja encima de la vela: `ANOMALIA NEGATIVA SIMULTANEA` (sesgo venta).
- Flecha cian debajo / violeta encima: senal AMPLIADA (tier WIDE del detector).
- Flecha naranja debajo / rosa encima: senal FUERTE (tier STRONG del detector).
- Recuadro pequeno abajo a la derecha con la ultima senal: hora del grafico y hora
  ET, tipo (incluye EXTENDIDA, AMPLIADA o FUERTE), SP Return, SP Z, NQ Return, NQ Z,
  senales recibidas y senales marcadas. Al pie del recuadro, la marca
  `seventeen` en Arial 7.
- Series ocultas `Senales recibidas` y `Senales marcadas` para verificacion.

Ajustes:

| Ajuste | Por defecto | Uso |
|---|---|---|
| `Senales (datos del detector)` | vacio | Lo rellena `actualizar_atas.py` (o se pega a mano). |
| `Horas a sumar para pasar a UTC` | 0 | Lo rellena solo `actualizar_atas.py` segun la zona horaria de MES/MNQ en ATAS. Solo se usa para mostrar la hora del grafico en el panel. A mano: 0 para UTC, 6 para UTC-6, -5 para UTC+5. |
| `Mostrar panel` | activado | Oculta o muestra el recuadro. |

Notas:

- Las senales son velas de 5 minutos cerradas. En un grafico de 1m la flecha cae
  en la vela de minuto que abre el bloque de 5m. En un grafico de 5m cae en la
  vela de las :00, :05, :10, etc. (hora del detector, en UTC).
- `Marcadas` puede ser menor que `Recibidas` si el historial cargado en el grafico
  no llega a todas las fechas o si el proveedor de datos tiene huecos. El panel lo
  muestra con los dos numeros.

## 7. Verificacion hecha

- `python -m unittest discover -s detector`: 76 pruebas OK.
- `python -m unittest discover -s tools`: 57 pruebas OK.
- Actualizacion en graficos de MES y MNQ: se corrigio que `actualizar_atas.py`
  solo buscaba graficos de MNQ y dejaba sin actualizar el grafico de MES (panel
  con `Recibidas: 0`). Ahora actualiza todos los graficos de MES y MNQ que ya
  tienen el indicador. Verificado en ATAS: MES 5m (seventwins) recibio 107 y
  marco 6; MNQ 1m (seventwins) recibio 107 y marco 1 (su historial es corto);
  MNQ 1m (sevendsniper) recibio 107 y marco 76. Las senales del MES 5m quedan en
  las velas de 5m en UTC (por ejemplo 2026-12-21 14:30 y 14:35).
- Detector v1.5.0 con datos reales de MES=F / MNQ=F, sesion regular, 60 dias:
  3787 velas, 69 senales base (37 positivas, 32 negativas), 8 extendidas, 22
  ampliadas y 8 fuertes (107 en total). La senal base y sus Z son identicas a
  v1.2 (comprobado por el backtest; la pequena diferencia de conteo con la
  tabla 2.1 es la revision de datos de Yahoo entre corridas).
- Backtest 5m / 15m / 1h: sin repintado y sin cambios en la senal base en las
  tres temporalidades; resultados en `signals/backtest.json`. Recall combinado
  en 5m: 58.5 % (base) -> 94.3 % (v1.5.0); precision 46.3 %; 0 senales
  pequenas nuevas.
- Grafica interactiva revisada en el navegador con v1.5.0: carga sin errores,
  zoom, cursor con datos y rombo de las ampliadas. En v1.5.0 el cuadrado hueco
  rojo/verde de la senal fuerte y su leyenda "Senal fuerte" se revisaron
  visualmente en pantalla.
- Indicador en ATAS (grafico MNQ 1m): codigo v1.5.0 actualizado y compilado; el
  panel reporta `Senales recibidas: 107` y `Senales marcadas: 76` en el
  historial cargado, con las series nuevas `Senal positiva fuerte` y `Senal
  negativa fuerte`. Se revisaron visualmente las flechas rosa (bajista) y
  naranja (alcista) de la senal fuerte en el grafico. El workspace WS17 se
  guardo con el indicador y el diseno original de 4 modulos.
- La tarea programada `Anomalias ATAS` se rehizo cada 3 minutos; la version
  anterior de 5 minutos ya no estaba registrada en el equipo.
- Senal del 2026-12-22 09:30 ET con futuros MES/MNQ:
  `SP Return -0.005578 | SP Z -29.15 | NQ Return -0.014555 | NQ Z -18.86`.
  Los numeros del video (`-0.005962 / -26.66` y `-0.015140 / -17.69`) coinciden
  con los indices de caja `^GSPC` / `^NDX`. El detector usa ahora MES/MNQ para
  coincidir con el grafico de ATAS; se puede volver a caja con `--sp ^GSPC --nq ^NDX`.
- Senal del 2026-12-23 09:40 ET: `14:40 UTC`, `08:40` hora de Mexico.
  Con futuros MES/MNQ: `SP Return +0.003379 | SP Z +9.86 | NQ Return +0.005506 | NQ Z +6.83`.
- Indicador en ATAS (grafico MNQ 1m, version anterior): 67 senales recibidas,
  39 marcadas en el historial cargado del grafico (el grafico tiene menos de 60
  dias cargados).
- Con v1.3.0 el codigo del indicador compilo en la libreria de ATAS
  (`scripts_update_source` con compilacion), pero en la ultima ejecucion no habia
  ningun grafico de MNQ abierto: las 80 senales (67 base + 13 extendidas) aun no
  se habian marcado en un grafico. Abre el grafico de MNQ y ejecuta
  `python tools\actualizar_atas.py --sin-detector`.
- Grafica generada con datos reales (`signals/grafico_anomalias.html`, 80 senales:
  67 base + 13 extendidas). No se reviso visualmente; el HTML se genero sin error.
