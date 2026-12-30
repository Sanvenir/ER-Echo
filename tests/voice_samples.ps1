param([Parameter(Mandatory)] [string] $Destination, [switch] $WithRole, [switch] $Context)
# Windows PowerShell 5.1. Generate local ASR inputs without sending audio to speakers.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$dir = [IO.Directory]::CreateDirectory($Destination).FullName
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $cn = $voice.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'zh-CN' } | Select-Object -First 1
    if (-not $cn) { throw 'Install a desktop zh-CN speech voice first.' }
    $voice.SelectVoice($cn.VoiceInfo.Name)
    $fmt = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
    $samples = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'fixtures/voice/samples.json') | ConvertFrom-Json
    if ($Context) {
        $extras = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'fixtures/voice/context.json') | ConvertFrom-Json
        foreach ($item in $extras.PSObject.Properties) {
            $samples | Add-Member -NotePropertyName $item.Name -NotePropertyValue $item.Value
        }
    }
    if ($WithRole) {
        $samples | Add-Member -NotePropertyName 'follow' -NotePropertyValue (ConvertFrom-Json '"\u4e8c\u53f7\u8ddf\u7740\u6211"')
    }
    foreach ($entry in $samples.PSObject.Properties) {
        if ($entry.Name -notmatch '^[a-z_]+$') { throw 'Bad sample name' }
        $voice.Rate = 1
        $voice.SetOutputToWaveFile((Join-Path $dir ($entry.Name + '.wav')), $fmt)
        try { $voice.Speak([string]$entry.Value) } finally { $voice.SetOutputToNull() }
    }
    Write-Output "Generated $(@($samples.PSObject.Properties).Count) samples with $($voice.Voice.Name)."
} finally { $voice.Dispose() }
