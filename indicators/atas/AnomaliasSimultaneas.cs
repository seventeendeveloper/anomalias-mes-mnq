// Indicador ATAS: Anomalias Simultaneas S&P 500 / Nasdaq 100 (MNQ)
//
// Muestra en los graficos de MES y MNQ las senales que detecta detector/anomaly_detector.py.
// El indicador no calcula anomalias por su cuenta ni inventa datos: solo pinta la
// lista de senales que el detector le entrega en la propiedad "Senales (datos del
// detector)".
//
//   Flecha verde = ANOMALIA POSITIVA SIMULTANEA (sesgo compra)
//   Flecha roja  = ANOMALIA NEGATIVA SIMULTANEA (sesgo venta)
//   Flechas cian/violeta = senal AMPLIADA (confianza media, tier WIDE del detector)
//   Flechas naranja/rosa = senal FUERTE (movimiento grande, tier STRONG del detector)
//   El panel muestra la marca "seventeen" en Arial 7.
//
// Actualizacion manual:
//   python tools/actualizar_atas.py
//   (ejecuta el detector y envia las senales nuevas a este indicador en los
//   graficos de MES y MNQ abiertos en ATAS).
//   Alternativa sin ATAS conectado: copia el contenido de signals/atas_senales.txt
//   y pegalo en la propiedad "Senales (datos del detector)" -> Aplicar.
//
// Hora: las velas del detector y de ATAS (GetCandle.Time) estan en UTC. La
// flecha se coloca por la hora UTC exacta de la vela, sin desfase. ATAS puede
// mostrar el eje en otra zona (por ejemplo Mexico, UTC-6); tools/actualizar_atas.py
// lee esa zona con timezones_get y rellena "Horas a sumar para pasar a UTC" solo
// para mostrar en el panel la hora del grafico. Si lo haces a mano: 0 si el
// grafico usa UTC; 5 si muestra UTC-5; -5 si muestra UTC+5.

namespace ATAS.Indicators.Technical;

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.ComponentModel.DataAnnotations;
using System.Drawing;
using System.Globalization;

using OFT.Attributes;
using OFT.Rendering.Context;
using OFT.Rendering.Tools;

[DisplayName("Anomalias Simultaneas SP/NQ (MNQ)")]
[Category(IndicatorCategories.TechnicalIndicators)]
[Display(Description = "Senales de anomalia estadistica simultanea S&P 500 / Nasdaq 100 generadas por el detector externo (detector/anomaly_detector.py).")]
public class AnomaliasSimultaneas : Indicator
{
    #region Constants

    private const string KindPositive = "ANOMALIA POSITIVA SIMULTANEA";
    private const string KindNegative = "ANOMALIA NEGATIVA SIMULTANEA";

    #endregion

    #region Nested types

    private sealed class SignalRow
    {
        public long Epoch;
        public string EtIso = "";
        public double SpReturn;
        public double SpZ;
        public double NqReturn;
        public double NqZ;
        public int Signal; // +1 positiva, -1 negativa
        public string Tier = "CORE"; // CORE, EXT (extendida), WIDE (ampliada) o STRONG (fuerte)
        public bool IsExtended => string.Equals(Tier, "EXT", StringComparison.OrdinalIgnoreCase);
        public bool IsWide => string.Equals(Tier, "WIDE", StringComparison.OrdinalIgnoreCase);
        public bool IsStrong => string.Equals(Tier, "STRONG", StringComparison.OrdinalIgnoreCase);

        public string Kind
        {
            get
            {
                var text = Signal > 0 ? KindPositive : KindNegative;
                if (IsExtended)
                    return text + " (EXTENDIDA)";
                if (IsWide)
                    return text + " (AMPLIADA)";
                if (IsStrong)
                    return text + " (FUERTE)";
                return text;
            }
        }
    }

    #endregion

    #region Fields

    private readonly ValueDataSeries _up = new("AnomaliasUpId", "Senal positiva")
    {
        Color = Color.FromArgb(0, 230, 118),
        VisualType = VisualMode.UpArrow
    };

    private readonly ValueDataSeries _down = new("AnomaliasDownId", "Senal negativa")
    {
        Color = Color.FromArgb(255, 82, 82),
        VisualType = VisualMode.DownArrow
    };

    // Senales ampliadas (tier WIDE): mismo dibujo de flecha, otro color.
    private readonly ValueDataSeries _upWide = new("AnomaliasUpWideId", "Senal positiva ampliada")
    {
        Color = Color.FromArgb(0, 188, 212),
        VisualType = VisualMode.UpArrow
    };

    private readonly ValueDataSeries _downWide = new("AnomaliasDownWideId", "Senal negativa ampliada")
    {
        Color = Color.FromArgb(186, 104, 200),
        VisualType = VisualMode.DownArrow
    };

    // Senales fuertes (tier STRONG): mismo dibujo de flecha, otro color.
    private readonly ValueDataSeries _upStrong = new("AnomaliasUpStrongId", "Senal positiva fuerte")
    {
        Color = Color.FromArgb(255, 179, 0),
        VisualType = VisualMode.UpArrow
    };

    private readonly ValueDataSeries _downStrong = new("AnomaliasDownStrongId", "Senal negativa fuerte")
    {
        Color = Color.FromArgb(255, 64, 129),
        VisualType = VisualMode.DownArrow
    };

    // Series ocultas: sirven para comprobar cuantas senales recibio el indicador y
    // cuantas coinciden con velas del grafico. No se dibujan.
    private readonly ValueDataSeries _loadedCount = new("AnomaliasLoadedId", "Senales recibidas")
    {
        IsHidden = true,
        VisualType = VisualMode.Hide
    };

    private readonly ValueDataSeries _markedCount = new("AnomaliasMarkedId", "Senales marcadas")
    {
        IsHidden = true,
        VisualType = VisualMode.Hide
    };

    private readonly Dictionary<long, SignalRow> _byEpoch = new();
    private List<SignalRow> _rows = new();

    private string _senalesTexto = "";
    private int _skippedLines;
    private int _utcShiftHours;
    private bool _showPanel = true;

    private readonly RenderFont _font = new("Arial", 8);
    private readonly RenderFont _brandFont = new("Arial", 7);
    private readonly RenderPen _borderPen = new(Color.FromArgb(90, 110, 140), 1);
    private const string BrandName = "seventeen";

    #endregion

    #region Properties

    [Display(Name = "Senales (datos del detector)", GroupName = "Detector",
        Description = "Lista que genera el detector (signals/atas_senales.txt). Formato por senal: utc_epoch|signal|sp_z|nq_z|sp_return|nq_return|hora_ET|tipo (CORE, EXT, WIDE o STRONG), separadas por ;",
        Order = 100)]
    public string Senales
    {
        get => _senalesTexto;
        set
        {
            var text = value ?? "";
            if (text == _senalesTexto)
                return;

            _senalesTexto = text;
            ParseSenales();
            RecalculateValues();
        }
    }

    [Display(Name = "Horas a sumar para pasar a UTC", GroupName = "Detector",
        Description = "Solo para mostrar la hora del grafico en el panel. Lo rellena tools/actualizar_atas.py segun la zona horaria de MNQ en ATAS. La flecha se coloca por la hora UTC de la vela. A mano: 0 si el grafico usa UTC; 5 si muestra UTC-5; -5 si muestra UTC+5.",
        Order = 120)]
    [Range(-12, 14)]
    public int UtcShiftHours
    {
        get => _utcShiftHours;
        set
        {
            if (_utcShiftHours == value)
                return;

            _utcShiftHours = value;
            RecalculateValues();
        }
    }

    [Display(Name = "Mostrar panel", GroupName = "Visualizacion",
        Description = "Muestra el recuadro con la ultima senal y el estado de las senales", Order = 200)]
    public bool ShowPanel
    {
        get => _showPanel;
        set
        {
            _showPanel = value;
            RedrawChart();
        }
    }

    #endregion

    #region ctor

    public AnomaliasSimultaneas()
        : base(true)
    {
        DenyToChangePanel = true;
        EnableCustomDrawing = true;
        SubscribeToDrawingEvents(DrawingLayouts.Final);

        DataSeries[0] = _up;
        DataSeries.Add(_down);
        DataSeries.Add(_upWide);
        DataSeries.Add(_downWide);
        DataSeries.Add(_upStrong);
        DataSeries.Add(_downStrong);
        DataSeries.Add(_loadedCount);
        DataSeries.Add(_markedCount);
    }

    #endregion

    #region Protected methods

    protected override void OnCalculate(int bar, decimal value)
    {
        if (bar == 0)
        {
            _up.Clear();
            _down.Clear();
            _upWide.Clear();
            _downWide.Clear();
            _upStrong.Clear();
            _downStrong.Clear();
            _loadedCount.Clear();
            _markedCount.Clear();
        }

        var candle = GetCandle(bar);
        var tick = InstrumentInfo?.TickSize ?? 0.25m;
        var row = FindSignal(candle.Time);

        _up[bar] = 0m;
        _down[bar] = 0m;
        _upWide[bar] = 0m;
        _downWide[bar] = 0m;
        _upStrong[bar] = 0m;
        _downStrong[bar] = 0m;

        if (row != null)
        {
            if (row.Signal > 0)
            {
                if (row.IsWide)
                    _upWide[bar] = candle.Low - tick * 2m;
                else if (row.IsStrong)
                    _upStrong[bar] = candle.Low - tick * 2m;
                else
                    _up[bar] = candle.Low - tick * 2m;
            }
            else
            {
                if (row.IsWide)
                    _downWide[bar] = candle.High + tick * 2m;
                else if (row.IsStrong)
                    _downStrong[bar] = candle.High + tick * 2m;
                else
                    _down[bar] = candle.High + tick * 2m;
            }
        }

        var running = bar > 0 ? (int)_markedCount[bar - 1] : 0;
        if (row != null)
            running++;

        _loadedCount[bar] = _rows.Count;
        _markedCount[bar] = running;
    }

    protected override void OnRender(RenderContext context, DrawingLayouts layout)
    {
        if (!_showPanel || ChartInfo == null || Container == null)
            return;

        var white = Color.FromArgb(235, 235, 235);
        var grey = Color.FromArgb(190, 198, 210);
        var green = Color.FromArgb(0, 228, 118);
        var red = Color.FromArgb(255, 82, 82);

        var lines = new List<(string Text, Color Color)>
        {
            ("ANOMALIAS SIMULTANEAS S&P 500 / NASDAQ 100", white)
        };

        if (_rows.Count == 0)
        {
            lines.Add(("Sin senales cargadas. Ejecuta: python tools/actualizar_atas.py", grey));
        }
        else
        {
            var last = _rows[0];
            foreach (var r in _rows)
            {
                if (r.Epoch > last.Epoch)
                    last = r;
            }

            lines.Add(($"{last.EtIso} ET | {last.Kind}", last.Signal > 0 ? green : red));
            lines.Add(($"Hora del grafico: {ChartTimeFromEpoch(last.Epoch, _utcShiftHours):yyyy-MM-dd HH:mm} | ET: {last.EtIso}", grey));
            lines.Add((
                $"SP Return: {FormatSigned(last.SpReturn, "+0.000000;-0.000000;0.000000")} | SP Z: {FormatSigned(last.SpZ, "+0.00;-0.00;0.00")}",
                white));
            lines.Add((
                $"NQ Return: {FormatSigned(last.NqReturn, "+0.000000;-0.000000;0.000000")} | NQ Z: {FormatSigned(last.NqZ, "+0.00;-0.00;0.00")}",
                white));
        }

        var marked = CurrentBar > 0 ? (int)_markedCount[CurrentBar - 1] : 0;
        var status = $"Recibidas: {_rows.Count} | Marcadas: {marked}";
        if (_skippedLines > 0)
            status += $" | Ignoradas: {_skippedLines}";
        lines.Add((status, grey));

        const int pad = 6;
        const int margin = 10;
        var lineHeight = context.MeasureString("Ag", _font).Height;
        var maxWidth = 0;
        foreach (var line in lines)
        {
            var width = (int)context.MeasureString(line.Text, _font).Width;
            if (width > maxWidth)
                maxWidth = width;
        }

        var brandHeight = context.MeasureString(BrandName, _brandFont).Height;
        var region = Container.Region;
        var panelWidth = maxWidth + pad * 2;
        var panelHeight = lines.Count * lineHeight + brandHeight + pad * 2 + 2;
        var x = Math.Max(region.X, region.Right - panelWidth - margin);
        var yPos = Math.Max(region.Y, region.Bottom - panelHeight - margin);
        var rect = new Rectangle(x, yPos, panelWidth, panelHeight);
        context.FillRectangle(Color.FromArgb(200, 16, 22, 34), rect);
        context.DrawRectangle(_borderPen, rect);

        var y = rect.Y + pad;
        foreach (var line in lines)
        {
            context.DrawString(line.Text, _font, line.Color, rect.X + pad, y);
            y += lineHeight;
        }

        // Marca del indicador: seventeen en Arial 7.
        context.DrawString(BrandName, _brandFont, Color.FromArgb(130, 180, 255), rect.X + pad, y + 2);
    }

    #endregion

    #region Private methods

    private static string FormatSigned(double value, string format)
        => value.ToString(format, CultureInfo.InvariantCulture);

    private static string ParseTier(string text)
    {
        var tier = (text ?? "").Trim().ToUpperInvariant();
        if (tier == "EXT")
            return "EXT";
        if (tier == "WIDE")
            return "WIDE";
        if (tier == "STRONG")
            return "STRONG";
        return "CORE";
    }

    private static DateTime ChartTimeFromEpoch(long epoch, int utcShiftHours)
        => DateTimeOffset.FromUnixTimeSeconds(epoch).UtcDateTime.AddHours(-utcShiftHours);

    private static double ParseDouble(string text)
    {
        return double.TryParse(text.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out var value)
            ? value
            : 0d;
    }

    private SignalRow FindSignal(DateTime chartTime)
    {
        if (_byEpoch.Count == 0)
            return null;

        // GetCandle.Time ya viene en UTC: se compara con el epoch UTC del detector.
        // No se suma UtcShiftHours aqui; ese ajuste es solo para mostrar la hora
        // local del grafico en el panel.
        var epoch = new DateTimeOffset(DateTime.SpecifyKind(chartTime, DateTimeKind.Utc)).ToUnixTimeSeconds();
        return _byEpoch.TryGetValue(epoch, out var row) ? row : null;
    }

    private void ParseSenales()
    {
        _rows = new List<SignalRow>();
        _byEpoch.Clear();
        _skippedLines = 0;

        if (string.IsNullOrWhiteSpace(_senalesTexto))
            return;

        // Formato de cada senal: utc_epoch|signal|sp_z|nq_z|sp_return|nq_return|hora_ET|tipo
        // tipo: CORE = senal base, EXT = extendida, WIDE = ampliada, STRONG = fuerte (campo opcional).
        // Las senales se separan con ';' o con saltos de linea.
        var chunks = _senalesTexto.Split(new[] { ';', '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);

        foreach (var chunk in chunks)
        {
            var item = chunk.Trim();
            if (item.Length == 0)
                continue;

            var fields = item.Split('|');
            if (fields.Length < 6)
            {
                _skippedLines++;
                continue;
            }

            if (!long.TryParse(fields[0].Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var epoch))
            {
                _skippedLines++;
                continue;
            }

            if (!int.TryParse(fields[1].Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var signal) || signal == 0)
            {
                _skippedLines++;
                continue;
            }

            var row = new SignalRow
            {
                Epoch = epoch,
                Signal = signal > 0 ? 1 : -1,
                SpZ = ParseDouble(fields[2]),
                NqZ = ParseDouble(fields[3]),
                SpReturn = ParseDouble(fields[4]),
                NqReturn = ParseDouble(fields[5]),
                EtIso = fields.Length > 6 ? fields[6].Trim() : "",
                Tier = ParseTier(fields.Length > 7 ? fields[7] : "")
            };

            _rows.Add(row);
            _byEpoch[epoch] = row;
        }
    }

    #endregion
}
