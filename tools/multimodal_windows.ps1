param(
    [ValidateSet('capabilities', 'ocr', 'transcribe')][string]$Action = 'capabilities',
    [string]$InputPath = '',
    [string]$Language = ''
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Await-WinRT($Operation, [Type]$ResultType) {
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.GetAwaiter().GetResult()
}

try {
    if ($Action -eq 'capabilities') {
        $ocrLanguages = @()
        $speechLanguages = @()
        try {
            Add-Type -AssemblyName System.Runtime.WindowsRuntime
            $ocrLanguages = @([Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
        } catch {}
        try {
            Add-Type -AssemblyName System.Speech
            $speechLanguages = @([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | ForEach-Object { $_.Culture.Name })
        } catch {}
        @{status='ready'; ocr_languages=$ocrLanguages; speech_languages=$speechLanguages} | ConvertTo-Json -Compress
        exit 0
    }
    if (-not (Test-Path -LiteralPath $InputPath -PathType Leaf)) {
        throw [System.IO.FileNotFoundException]::new('Input media does not exist')
    }
    if ($Action -eq 'ocr') {
        Add-Type -AssemblyName System.Runtime.WindowsRuntime
        [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
        [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
        [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
        if ($Language) {
            $recognizerLanguage = New-Object Windows.Globalization.Language($Language)
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($recognizerLanguage)
        } else {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
        }
        if ($null -eq $engine) { throw [System.NotSupportedException]::new('No installed OCR language') }
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($InputPath)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
            try {
                $result = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                $lineBoxes = @($result.Lines | ForEach-Object {
                    $words = @($_.Words | ForEach-Object {
                        @{text=$_.Text; x=[double]$_.BoundingRect.X; y=[double]$_.BoundingRect.Y;
                          width=[double]$_.BoundingRect.Width; height=[double]$_.BoundingRect.Height}
                    })
                    $left = ($words | ForEach-Object { $_.x } | Measure-Object -Minimum).Minimum
                    $top = ($words | ForEach-Object { $_.y } | Measure-Object -Minimum).Minimum
                    $right = ($words | ForEach-Object { $_.x + $_.width } | Measure-Object -Maximum).Maximum
                    $bottom = ($words | ForEach-Object { $_.y + $_.height } | Measure-Object -Maximum).Maximum
                    @{text=$_.Text; x=$left; y=$top; width=($right-$left); height=($bottom-$top); words=$words}
                })
                @{status='ready'; text=$result.Text; lines=$lineBoxes; text_angle=$result.TextAngle;
                  language=$engine.RecognizerLanguage.LanguageTag; confidence=$null; engine='windows_ocr'} | ConvertTo-Json -Compress -Depth 8
            } finally { $bitmap.Dispose() }
        } finally { $stream.Dispose() }
    } else {
        Add-Type -AssemblyName System.Speech
        $available = @([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers())
        $recognizer = if ($Language) { $available | Where-Object { $_.Culture.Name -eq $Language } | Select-Object -First 1 } else { $available | Select-Object -First 1 }
        if ($null -eq $recognizer) { throw [System.NotSupportedException]::new('No installed speech language') }
        $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($recognizer)
        try {
            $grammar = New-Object System.Speech.Recognition.DictationGrammar
            $engine.LoadGrammar($grammar)
            $engine.SetInputToWaveFile($InputPath)
            $segments = @()
            for ($index = 0; $index -lt 1000; $index++) {
                try { $result = $engine.Recognize() }
                catch {
                    # SAPI releases its WAV input at EOF; another Recognize()
                    # then raises InvalidOperationException instead of null.
                    if ($segments.Count -gt 0 -and $engine.AudioState.ToString() -eq 'Stopped') { break }
                    throw
                }
                if ($null -eq $result) { break }
                $segments += @{text=$result.Text; confidence=[double]$result.Confidence;
                    start_seconds=$result.Audio.AudioPosition.TotalSeconds; duration_seconds=$result.Audio.Duration.TotalSeconds}
            }
            @{status='ready'; text=(($segments | ForEach-Object { $_.text }) -join ' '); segments=$segments;
              language=$recognizer.Culture.Name; engine='windows_speech'} | ConvertTo-Json -Compress -Depth 5
        } finally { $engine.Dispose() }
    }
} catch {
    @{status='error'; error_type=$_.Exception.GetType().Name; error=$_.Exception.Message} | ConvertTo-Json -Compress
    exit 1
}
