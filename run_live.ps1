<#
.SYNOPSIS
    实时模式：麦克风 + 系统声 -> 逐句转写 -> 网页实时出笔记。

.EXAMPLE
    pwsh -NoProfile -File .\run_live.ps1 -Module module_tinda

.EXAMPLE
    pwsh -NoProfile -File .\run_live.ps1 -Wav .\data\chunks\test.wav -Speed 8
#>
param(
    [string]$Rulebook = '',
    [string]$Module = '',
    [int]$Port = 8765,
    [string]$Wav = '',
    [double]$Speed = 1.0,
    [string]$Title = '实时跑团',
    [string]$Profile = '',
    [ValidateSet('mic', 'cueboard')]
    [string]$Input = 'mic',
    [string]$CueboardAddr = '127.0.0.1:8767'
)

function Read-RulebookChoice {
    # 从 data/terms 中读取规则包，交互选择；回车使用第一个（coc7）
    $termsDir = Join-Path $PSScriptRoot 'data\terms'
    $items = @(
        if (Test-Path -LiteralPath $termsDir) {
            Get-ChildItem -LiteralPath $termsDir -Filter '*.json' | Sort-Object Name | ForEach-Object {
                try {
                    $data = Get-Content -Raw -Encoding UTF8 -LiteralPath $_.FullName | ConvertFrom-Json
                    if ($data.scope -eq 'rulebook') {
                        $label = $_.BaseName
                        if ($data.name) { $label = $data.name }
                        [pscustomobject]@{ Key = $_.BaseName; Name = $label }
                    }
                } catch { }
            }
        }
    )
    if ($items.Count -eq 0) { return 'coc7' }
    Write-Host '请选择规则包：' -ForegroundColor Cyan
    for ($i = 0; $i -lt $items.Count; $i++) {
        Write-Host ("  [{0}] {1} ({2})" -f ($i + 1), $items[$i].Name, $items[$i].Key)
    }
    $answer = Read-Host ("输入编号或规则包名，直接回车默认 {0}" -f $items[0].Key)
    if ([string]::IsNullOrWhiteSpace($answer)) { return $items[0].Key }
    $answer = $answer.Trim()
    $byKey = $items | Where-Object { $_.Key -eq $answer } | Select-Object -First 1
    if ($byKey) { return $byKey.Key }
    $num = 0
    if ([int]::TryParse($answer, [ref]$num) -and $num -ge 1 -and $num -le $items.Count) {
        return $items[$num - 1].Key
    }
    return $answer
}

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
# 笔记功能暂搁置，默认不调用模型；需要时外部显式设置 LLM_DISABLED=0
if (-not $env:LLM_DISABLED) { $env:LLM_DISABLED = '1' }

if (-not $Rulebook) {
    if ([Console]::IsInputRedirected) {
        $Rulebook = 'coc7'
    } else {
        $Rulebook = Read-RulebookChoice
    }
}
Write-Host "规则包：$Rulebook" -ForegroundColor DarkGray

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw "虚拟环境不存在：$py"
}

$cliArgs = @('live.py', '--port', "$Port", '--rulebook', $Rulebook, '--title', $Title)
if ($Module) { $cliArgs += @('--module', $Module) }
if ($Profile) { $cliArgs += @('--profile', $Profile) }
if ($Wav) { $cliArgs += @('--wav', $Wav, '--speed', "$Speed") }
$cliArgs += @('--input', $Input)
if ($Input -eq 'cueboard') { $cliArgs += @('--cueboard-addr', $CueboardAddr) }

& $py @cliArgs
