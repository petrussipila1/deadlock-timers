# Persistent Windows.Media.Ocr worker (PowerShell 5.1, built-in WinRT only).
# Protocol: one Windows image path per stdin line -> one JSON line on stdout:
#   {"ok":true,"text":"12:34","words":[{"t":"12:34","x":..,"y":..,"w":..,"h":..}],"ms":3.1}
#   {"ok":false,"err":"..."}
# The first line written is {"ready":true,"lang":"en-US"} (or ready:false + err).
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding $false
function Emit($obj) { [Console]::Out.WriteLine(($obj | ConvertTo-Json -Compress -Depth 4)); [Console]::Out.Flush() }
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]
    $asTaskGen = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    function Await($op, [Type]$t) {
        $task = $asTaskGen.MakeGenericMethod($t).Invoke($null, @($op))
        $null = $task.Wait(5000)
        if (-not $task.IsCompleted) { throw "winrt timeout" }
        $task.Result
    }
    # Only the user-profile languages' OCR packs are installed (any language).
    # Digits and ':' are language-neutral, so take whatever exists.
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $engine) {
        foreach ($lang in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            if ($null -ne $engine) { break } } }
    if ($null -eq $engine) { throw "no OCR language pack available" }
    Emit @{ ready = $true; lang = $engine.RecognizerLanguage.LanguageTag }
} catch {
    Emit @{ ready = $false; err = "$_" }; exit 2
}
$sw = New-Object System.Diagnostics.Stopwatch
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq 'QUIT') { break }
    $path = $line.Trim()
    if ($path -eq '') { continue }
    $sw.Restart()
    try {
        # read bytes and close the file at once (the writer reuses the path)
        $bytes = [System.IO.File]::ReadAllBytes($path)
        $ms = New-Object System.IO.MemoryStream(, $bytes)
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
        try {
            $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
            $bmp.Dispose()
        } finally { $stream.Dispose(); $ms.Dispose() }
        $words = @()
        foreach ($ln in $res.Lines) { foreach ($w in $ln.Words) {
            $r = $w.BoundingRect
            $words += @{ t = $w.Text; x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height } } }
        Emit @{ ok = $true; text = $res.Text; words = $words; ms = [math]::Round($sw.Elapsed.TotalMilliseconds, 2) }
    } catch {
        Emit @{ ok = $false; err = "$_"; ms = [math]::Round($sw.Elapsed.TotalMilliseconds, 2) }
    }
}
