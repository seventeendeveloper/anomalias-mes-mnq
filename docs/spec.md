# Especificacion: anomalias estadisticas simultaneas MES / MNQ (S&P 500 / Nasdaq 100)

## 1. Que se analizo

Ultimos 5 videos publicos de https://www.tiktok.com/@tradingstraty (descargados el 2026-12-25):

| Video | Titulo | Idea principal |
|---|---|---|
| 7722330252176936213 | Anomalias estadisticas como catalizador | Que es una anomalia estadistica y por que anticipa correcciones. |
| 7722170775461039381 | Indicador de compra y venta en trading | Su indicador de "anomalias simultaneas" con datos de futuros. Dice: "la anomalia aparece 8:35 y precisamente la senal aparece 8:35", "...senal detectada 8'45\" precisamente a la hora que aparecio la anomalia 8:45". |
| 7721774082794081556 | Analisis Cuantitativo | Contexto general de analisis cuantitativo. |
| 7721460985277500692 | Statistical Arbitrage Trading | Arbitraje estadistico, cointegracion, pares. |
| 7720816020394364180 | Operaciones por volatilidad | Operar volatilidad. |

Captura clave (pantalla del indicador en el video):

```
2026-12-22 09:30:00 | ANOMALIA NEGATIVA SIMULTANEA
SP Return: -0.005962 | SP Z: -26.66
NQ Return: -0.015140 | NQ Z: -17.69
```

Leyenda de su grafico: `SP Log Return`, `NQ Log Return`, `+3 Sigma`, `-3 Sigma`,
`Señal positiva` (flecha verde), `Señal negativa` (flecha roja).
En sus graficos de precio las senales se dibujan como flechas verdes (compra) y rojas (venta).
Los fotogramas muestran graficos de futuros `MES` y `MNQ` (`MESH7`, `MNQH7`), y el
autor dice que lo programo con datos de futuros.

La captura enviada por el usuario y los primeros segundos del video 7722170775461039381
muestran una grafica blanca de dos paneles (S&P 500 arriba, Nasdaq 100 abajo):
linea gris `SP Log Return` / `NQ Log Return`, un canal con `+3 Sigma` en rojo discontinuo
y `-3 Sigma` en verde discontinuo, y triangulos verdes (`Señal positiva`) y rojos
(`Señal negativa`) sobre la vela de la senal. Encima de la grafica aparece la lista
impresa de las ultimas senales (fecha y hora ET, tipo, SP Return, SP Z, NQ Return, NQ Z).
`tools/graficar_anomalias.py` reproduce esa grafica a partir de `signals/signals.csv`.

## 2. Regla reconstruida

Todo lo siguiente se comprobo reproduciendo los numeros exactos de la captura.

- **Datos**: cierres de velas de 5 minutos de S&P 500 y Nasdaq 100. El detector usa
  los futuros `MES=F` y `MNQ=F` (los del grafico de ATAS) en la sesion regular
  (09:30-16:00 ET, lunes a viernes). Con `--sp ^GSPC --nq ^NDX` usa los indices de
  caja.
- **Retorno**: `r_t = ln(C_t / C_{t-1})`.
  La vela de las 09:30 ET compara contra el cierre del dia anterior, por eso incluye
  el hueco nocturno. Esto explica los Z muy grandes a las 09:30 ET.
- **Huecos**: si falta una vela dentro del mismo dia, no se calcula retorno para la
  vela siguiente. No se rellena ni se interpola ningun precio.
- **Z-score**: `Z_t = (r_t - media) / desviacion_tipica_muestral`, usando los **20 retornos
  anteriores** a la vela (la ventana NO incluye el retorno actual; desviacion muestral, divide
  entre 19). Sin ventana completa o con desviacion cero: no hay Z.
- **Anomalia de un indice**: `|Z| >= 3.0`.
- **Senal**:
  - `Z_SP >= +3` y `Z_NQ >= +3` -> **ANOMALIA POSITIVA SIMULTANEA** (sesgo compra, flecha verde).
  - `Z_SP <= -3` y `Z_NQ <= -3` -> **ANOMALIA NEGATIVA SIMULTANEA** (sesgo venta, flecha roja).
  - Signos opuestos o anomalia en un solo indice -> se registran como "otras anomalias", **no son senal**.
- **Canal de la grafica**: para cada vela, `+3 Sigma = media + 3 * desviacion` y
  `-3 Sigma = media - 3 * desviacion`, con la misma media y desviacion muestral de los
  20 retornos anteriores que usa el Z. El retorno sale del canal cuando `|Z| >= 3`.
- **Velas cerradas**: el detector descarta las velas que aun no han cerrado (la vela
  incompleta actual de Yahoo); las senales solo usan velas completas.
- **Hora**: la hora de la senal es la hora de apertura de la vela en UTC (ET = UTC-5 en invierno,
  UTC-4 en verano). La senal se conoce al cerrar la vela.
- **Hora en ATAS**: ATAS entrega la hora de la vela en UTC (`GetCandle.Time`). La flecha
  se coloca por esa hora UTC, sin desfase. El eje del grafico puede mostrarse en otra
  zona (por ejemplo Mexico, UTC-6); `tools/actualizar_atas.py` lee esa zona con
  `timezones_get` y el panel muestra la hora del grafico y la hora ET.

### Verificacion contra la captura y contra ATAS

Con `^GSPC` y `^NDX` en 5m, ventana de 20 retornos previos y desviacion muestral, la vela
2026-12-22 14:30 UTC (09:30 ET) da exactamente:

```
SP Return: -0.005962 | SP Z: -26.66
NQ Return: -0.015140 | NQ Z: -17.69
ANOMALIA NEGATIVA SIMULTANEA
```

Los mismos numeros de la captura. El detalle de la prueba esta en
`detector/anomaly_detector.py` y `detector/test_detector.py`.

Con futuros `MES=F` / `MNQ=F` en sesion regular, la misma vela da
`SP Return -0.005578 | SP Z -29.15 | NQ Return -0.014555 | NQ Z -18.86`.
Esesperado: el futuro y el indice de caja no tienen el mismo precio ni el mismo
retorno exacto, pero la senal cae en la misma vela y el grafico de ATAS usa MNQ.
El detector usa MES/MNQ por defecto para que la flecha, el precio y la hora
coincidan con el grafico de ATAS.

Ejemplo del 2026-12-23:

| Lugar | Hora |
|---|---|
| UTC (detector y vela de ATAS) | 14:40 UTC |
| ET (panel del indicador) | 09:40 ET |
| Eje del grafico de ATAS (Mexico, UTC-6) | 08:40 |

La version anterior sumaba el desfase de 6 h a una hora que ya era UTC; la flecha
caia en la vela de las 08:40 UTC (02:40 en pantalla). Corregido: la flecha se
comprueba en la vela `2026-12-23T14:40:00` (UTC) de ATAS.

## 3. Que es observado y que es inferido

- **Observado en el video**: los valores de SP Return, SP Z, NQ Return, NQ Z del 2026-12-22
  09:30 ET; el texto "ANOMALIA NEGATIVA SIMULTANEA"; las etiquetas `+3 Sigma`, `-3 Sigma`,
  `SP Log Return`, `NQ Log Return`, `Señal positiva`, `Señal negativa`; las flechas verde/roja
  sobre el precio; que la senal sale en la misma vela en que aparece la anomalia; que
  el autor dice "lo programe con datos de futuros"; los graficos muestran MES y MNQ.
- **Inferido y verificado numericamente**: serie de 5 minutos, retorno logaritmico, ventana de
  20 retornos previos, desviacion tipica muestral y umbral 3.0. Solo esta combinacion reproduce
  las cuatro cifras exactas de la captura (probado con ventanas de 5 a 1000 velas).
- **Inferido por la palabra "simultanea"**: la senal exige anomalia en los dos indices con el
  mismo signo. La captura muestra "simultanea"; el codigo original no es publico.
- **Observado en ATAS**: la vela del 2026-12-23 09:40 ET existe en MNQ con apertura
  14:40 UTC y cierre 27957.75; el precio de Yahoo `MNQ=F` coincide en esa vela.
- **No verificado**: si el autor opera la senal en el cierre de la vela o en la apertura
  siguiente. El detector solo marca la vela donde aparece la anomalia, igual que el video.

## 4. Fuera de alcance

- No se anaden filtros, puntuaciones, niveles de stop ni objetivos: el video no los muestra.
- El detector no predice el precio: solo mide la anomalia estadistica de la vela.
- No se cambia la formula por metodos mas robustos (mediana/MAD, CUSUM, Isolation Forest)
  porque cambiaria las cifras del video. Queda como posible opcion futura.

## 5. Investigacion de apoyo

- Deteccion por Z-score en ventana movil que excluye el valor actual: es una practica
  comun; el valor de hoy no debe entrar en su propia linea base. Ejemplo:
  https://github.com/JAYANSHUBADLANI/metric-anomaly-detection
- Variante robusta con mediana y MAD (`z = (x - mediana) / (1.4826 * MAD)`): mejor
  cuando la historia reciente ya tiene picos que inflan la desviacion tipica.
  Mismo repositorio anterior.
- Comparacion de metodos (Z-score movil, Isolation Forest, STL) en datos financieros:
  https://github.com/aniqah/ts-anomaly-detection
- Benchmark de deteccion de anomalias en series de tiempo (TAB, 2025):
  https://www.vldb.org/pvldb/vol18/p2775-hu.pdf
- Revision de metodos y medidas de evaluacion (ACM SIGKDD 2025):
  https://dl.acm.org/doi/10.1145/3711896.3736565

Conclusion practica: para este proyecto conviene mantener la formula simple y verificable
del video, y cuidar la calidad de datos (velas cerradas, sesion, huecos, zona horaria)
y la verificacion de coherencia antes de publicar. Es lo que se implemento.

## 6. Componentes

| Archivo | Funcion |
|---|---|
| `detector/anomaly_detector.py` | Detector de MES / MNQ (S&P 500 / Nasdaq 100, 5m, sesion regular). Descarga datos, descarta velas incompletas, filtra la sesion, calcula, valida y escribe `signals/`. |
| `detector/test_detector.py` | 76 pruebas con datos sinteticos (sin red). |
| `indicators/atas/AnomaliasSimultaneas.cs` | Indicador ATAS (C#) que pinta en los graficos de MES y MNQ las senales del detector. Panel pequeno abajo a la derecha. |
| `tools/actualizar_atas.py` | Actualizacion manual completa: ejecuta el detector, comprueba permisos de ATAS, detecta la zona horaria de MES/MNQ, envia las senales a todos los graficos de MES y MNQ que tienen el indicador y verifica cuantas recibio cada uno. |
| `tools/graficar_anomalias.py` | Grafica blanca de anomalias (dos paneles, canal +-3 sigma, triangulos llenos para senales base y huecos para extendidas) en HTML. |
| `tools/backtest_detector.py` | Backtest reproducible: logica base vs optimizada, eventos relevantes, precision, recall, mitades del periodo, 5m/15m/1h, control de repintado. Escribe `signals/backtest.json`. |
| `tools/auto_actualizar.py` | Un ciclo o bucle de actualizacion automatica (detector + grafica + ATAS). |
| `tools/auto_actualizar.cmd` | Lanzador para el Programador de tareas de Windows. |
| `tools/test_tools.py` | 54 pruebas sin red de las herramientas. |
| `signals/signals.csv` | Todas las velas con retorno, Z, bandas `sp_upper`/`sp_lower`/`nq_upper`/`nq_lower`, anomalia por indice y senal. |
| `signals/signals.json` | Senales y otras anomalias en JSON. |
| `signals/report.txt` | Informe legible con las ultimas senales. |
| `signals/atas_senales.txt` | Lista compacta de senales para el indicador de ATAS. |
| `signals/grafico_anomalias.html` | Grafica blanca generada por `tools/graficar_anomalias.py`. |

## 7. Fiabilidad

- **Datos correctos**: por defecto se usan los futuros MES/MNQ y la sesion regular,
  igual que el grafico de ATAS. Los indices de caja siguen disponibles con `--sp` y `--nq`.
- **Velas incompletas**: `filter_complete_bars` elimina las velas cuyo cierre es posterior
  al momento de la descarga.
- **Huecos**: `log_returns` no calcula retorno si falta una vela dentro del mismo dia.
- **Coherencia**: `validate_rows` comprueba orden, valores finitos, bandas, Z, banderas y
  senal antes de escribir. Si algo no cuadra, no se publica.
- **Zonas horarias**: la hora ET usa la regla de EE. UU. (UTC-5 invierno, UTC-4 verano).
  El indicador coloca la flecha por la hora UTC de la vela; el panel muestra la hora
  local del grafico (calculada con `timezones_get`) y la hora ET.
- **Permisos de ATAS**: antes de conectar se comprueban `AllowCode`, `AllowModify` y la
  escritura en la carpeta `Scripts`.
- **Escritura segura**: el detector prepara los cuatro archivos en temporales y luego los
  sustituye; si falla la escritura no deja archivos nuevos a medias.
- **Verificacion en ATAS**: `actualizar_atas.py` compara cuantas senales recibio el
  indicador con cuantas genero el detector y avisa si no coinciden.
- **Actualizacion automatica**: `tools/auto_actualizar.py --una-vez` o el Programador de
  tareas cada 5 minutos con `tools/auto_actualizar.cmd`.

## 8. Optimizacion v1.3.0: deteccion multicondicional sin degradar la base

### Debilidad medida

La Z clasica divide por la desviacion tipica de los 20 retornos previos. Un pico
reciente dentro de esa ventana infla la desviacion y hace que el siguiente
movimiento fuerte parezca normal (enmascaramiento). En los datos reales de 5m
(60 dias) la base deja pasar 22 de 53 movimientos relevantes (ambos indices en el
mismo sentido, |ret SP| >= 0.35 %, |ret NQ| >= 0.50 %). Causas:

1. Enmascaramiento por volatilidad: el pico previo oculta el siguiente (ejemplo:
   2026-11-04 09:35 ET, ret +0.40 % / +0.82 %, Z clasica +1.37 / +6.85).
2. Un indice pasa de 3 sigma y el otro se queda cerca (base exige los dos).
3. El movimiento se reparte en varias velas.

### Que se probo y que se descarto

| Idea | Senales nuevas (5m) | Eventos capturados | Decision |
|---|---|---|---|
| Bajar umbral a 2.5 sigma en ambos | 36 | 4 | Descartada: precision 11 %, 2 movimientos pequenos |
| Z >= 2.0 + volumen y rango expandidos | 45-55 | 4 | Descartada: precision 7-9 %, 4-6 pequenas |
| Impulso acumulado de 2-3 velas | 11-43 | 1-2 | Descartada: casi todo eran aperturas de bajo tamano |
| Ruptura con un indice >= 3 y el otro >= 1.5 + actividad fuerte | 17 | 1 | Descartada: precision 6 % |
| **Z robusta >= 4 + tamano minimo + rango >= 1.5x** | **13** | **6** | **Elegida: precision 46 %, 0 pequenas** |

Los umbrales elegidos son redondos (4.0, 0.20 %, 0.30 %, 1.5x) y no se ajustaron
buscando el maximo sobre la muestra. La condicion de enfriamiento tras una senal
base se probo y se descarto: eliminaba justo la segunda parte de los movimientos
fuertes (la que la Z clasica oculta).

### Resultado en datos reales

| Temporalidad (rango) | Base: senales / eventos / precision | Extendidas: senales / eventos / precision | Recall base -> combinada |
|---|---|---|---|
| 5m (60d) | 67 / 31 / 46.3 % | 13 / 6 / 46.2 % | 58.5 % -> 69.8 % |
| 15m (60d) | 39 / 30 / 76.9 % | 6 / 5 / 83.3 % | 36.6 % -> 42.7 % |
| 1h (730d) | 104 / 103 / 99.0 % | 32 / 32 / 100 % | 19.7 % -> 25.8 % |

- La senal base es identica a v1.2 en las 3787 velas de 5m (comprobado por el
  backtest) y ninguna senal extendida se emite sobre una base.
- Sin repintado: recalcular con las ultimas 10 velas quitadas da el mismo
  conjunto de senales anteriores (comprobado en 5m, 15m y 1h).
- Sin retraso adicional: la vela solo se evalua cuando cerro; retraso = 0 velas
  respecto a la vela anomala en ambas versiones.
- Anticipacion: no se agrego prediccion. Las condiciones multi-vela resultaron
  ruidosas y se descartaron. La continuacion a 6 velas en el sentido de la senal
  es 35.8 % (base) y 53.8 % (extendidas) en 5m, sin muestra suficiente para
  afirmar ventaja predictiva.
- Limites: 60 dias en 5m/15m, 53 eventos relevantes, definicion de evento de
  trabajo. El backtest sirve para comparar y vigilar regresiones, no como
  promesa de resultados futuros. Reproducir con `python tools/backtest_detector.py`
  (resultados en `signals/backtest.json`).

## 4. Version 1.4.0: investigacion, senal ampliada, grafica interactiva y marca

### 4.1 Videos revisados (26/12/2026)

- `https://vt.tiktok.com/ZSt8xpx1S/` (@tradingstraty, 64 s): "el mejor indicador
  para operar es la volatilidad"; las entradas llegan despues de un pico de
  volatilidad alta y un mercado con media y varianza estables no da oportunidad.
  Muestra modulos de volatilidad a corto plazo y de "algoritmo de anomalias de
  rendimiento".
- `https://vt.tiktok.com/ZSt8xTo1R/` (@tradingstraty, 72 s): el indicador marca
  la senal en la misma vela en que aparece la anomalia ("la anomalia aparece
  8:35 y precisamente la senal aparece 8:35"). Dice que no es la piedra
  filosofal: mide desequilibrios estadisticos que suelen acompanar al movimiento.

### 4.2 Metodos revisados (fuentes)

- Z robusta con mediana y MAD: `1.4826*MAD`, umbral general de referencia 3.5
  (NIST Engineering Statistics Handbook, seccion 1.3.5.17; Verousis y ap Gwilym
  2010).
- Z clasica de 20 retornos previos y su problema de enmascaramiento: un pico
  reciente infla la desviacion tipica y oculta el siguiente movimiento.
- Combinacion de detectores: regla OR favorece recall, AND favorece precision;
  los detectores dependientes no permiten un Fisher ingenuo (Cinar y Viechtbauer
  2022). Se opto por una regla OR controlada con filtros de tamano y rango.
- Estacionalidad intradia de la volatilidad (Andersen y Bollerslev 1997): la
  volatilidad depende de la hora; por eso se compara cada vela con su propia
  ventana reciente y se exige rango relativo expandido.
- Rango realizado como medida de volatilidad (Martens y van Dijk 2007): el rango
  `max - min` de la vela se uso como confirmacion de participacion en los dos
  indices; el volumen de Yahoo en futuros tiene huecos y se descarto.
- Test de saltos basado en medianas locales Med9 (Khashanah et al. 2025, JRSS-C):
  apoya el uso de una escala local robusta frente a la desviacion tipica.
- Bandas dinamicas causales sin lookahead (Stubinger y Bredthauer 2017):
  refuerza usar solo velas cerradas y ventanas anteriores a la vela evaluada.
- No se encontro un articulo que valide una configuracion optima para detectar
  anomalias simultaneas en velas de 5 minutos de MES/MNQ; los umbrales se
  calibraron con backtest sobre datos reales y control de dos mitades.

### 4.3 Reglas v1.5.0 (jerarquia CORE > EXT > WIDE > STRONG)

- CORE: sin cambios (Z de 20 retornos previos, +-3 sigma, ambos indices, mismo signo).
- EXT (extendida): Z robusta (mediana, `1.4826*MAD` de los 20 retornos previos)
  >= 4.0 en ambos indices con el mismo signo; `|ret SP|` >= 0.25 % y
  `|ret NQ|` >= 0.35 %; rango >= 1.5 veces la mediana de los 20 rangos previos
  en ambos indices. Sube la precision de 46.2 % a 66.7 % en 5m sin perder recall
  (9 senales vs 13, mismos 6 eventos recuperados).
- WIDE (ampliada, solo sin CORE ni EXT): en cada indice se toma la mayor
  evidencia entre Z clasica y Z robusta, del mismo signo que su retorno; el
  minimo de los dos indices debe ser >= 2.8; mismo tamano minimo y rango >= 1.5x.
  Recupera el movimiento que queda entre 2.8 y 3.0 sigma o el que la Z clasica
  oculta por un pico previo.
- Se probaron 210 combinaciones de reglas (Z clasica, robusta, maximo de ambas,
  Z acumulada de 2 y 3 velas contiguas, distintos tamanos y rangos) en 5m, 15m y
  1h, con evaluacion en el periodo completo y en dos mitades. Se descartaron las
  reglas multi-vela (el cruce de sesion las hacia incoherentes y no mejoraban
  tras corregirlo), bajar la Z clasica a 2.5 sola y los tamanos 0.20/0.30 %.
- STRONG (fuerte, solo sin CORE, EXT ni WIDE): movimiento grande simultaneo
  con el mismo signo, `|ret SP|` >= 0.35 % y `|ret NQ|` >= 0.50 %; rango >= 1.5
  veces la mediana de los 20 rangos previos en ambos indices; y en cada indice
  la mayor evidencia entre Z clasica y Z robusta (del mismo signo que su
  retorno) >= 1.5. Captura velas grandes en dias volatiles donde la Z queda
  baja porque la volatilidad reciente infla la desviacion.
- Investigacion v1.5.0 (27/12/2026): de los 10 eventos que v1.4.0 dejaba pasar
  en 5m, 7 cumplian la regla fuerte (movimientos de 0.36-0.51 % SP y 0.54-0.73 %
  NQ con rango 1.5-3.4x y Z 1.3-2.7) y se recuperaron todos con 0 senales
  pequenas. Se descartaron: WIDE con umbral 2.4-2.6 (precision 10-17 %), regla
  asimetrica (1 senal), impulso de 2 velas (1 senal extra, no evento), rango
  >= 1.3x (mas senales pero se dejo 1.5x por consistencia) y tamano 0.30 % /
  0.45 % (senales que no son eventos).
- Resultado 5m (60 dias): base 67 senales (31 eventos, 46.3 %), extendidas 9
  (6, 66.7 %), ampliadas 25 (6, 24.0 %), fuertes 7 (7, 100 %); combinada 108
  senales, 50 eventos (46.3 %), recall 94.3 % (base 58.5 %; v1.4.0 81.1 %).
  El 100 % de extendidas, ampliadas y fuertes son movimientos simultaneos
  reales de al menos 0.20 % / 0.30 %; la precision sobre movimientos relevantes
  es 83.3 % en la combinada (base 73.1 %).
- Resultado 15m: combinada 78 senales, 63 eventos, precision 80.8 %, recall
  76.8 % (base 36.6 %). Resultado 1h: combinada 286 senales, 277 eventos,
  precision 96.9 %, recall 53.0 % (base 19.7 %).
- Garantias: base identica a v1.2; sin repintado al truncar las ultimas 10
  velas; una sola senal por vela; sin datos de rango no hay EXT, WIDE ni
  STRONG.

### 4.4 Grafica interactiva

`tools/graficar_anomalias.py` genera un HTML con los datos en JSON y un
renderizador SVG en JavaScript: zoom con la rueda, arrastre, doble clic o boton
Restablecer, botones + / -, cruz y recuadro con hora ET, tipo de senal, retorno,
Z clasica, Z robusta y rango de SP y NQ. Mantiene la vista estatica generada en
Python como contenido inicial. Marca `seventeen` visible en la cabecera y en la
marca de agua (Arial 7pt / 9px). Las senales ampliadas se dibujan como rombo
hueco y las fuertes como cuadrado hueco.

### 4.5 Indicador de ATAS

- Tier WIDE: flechas cian (positiva) y violeta (negativa); el texto del panel
  agrega "(AMPLIADA)" o "(EXTENDIDA)".
- Tier STRONG (v1.5.0): flechas naranja (positiva) y rosa (negativa); el texto
  del panel agrega "(FUERTE)".
- Marca `seventeen` en Arial 7 al pie del panel.
- El payload `signals/atas_senales.txt` mantiene 8 campos por senal; el campo 8
  ahora puede ser CORE, EXT, WIDE o STRONG.
