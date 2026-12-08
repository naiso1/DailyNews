[CmdletBinding()]
param(
    [ValidateSet('interior', 'exterior')][string]$Edition = 'interior'
)
$ErrorActionPreference = 'Stop'
$exterior = $Edition -eq 'exterior'
$taskName = if ($exterior) { 'DailyNewsExteriorServer' } else { 'DailyNewsServer' }
$root = 'C:\Users\Administrator\Desktop\' + $(if ($exterior) { 'DailyNewsExterior' } else { 'DailyNews' })
$entry = Join-Path $root $(if ($exterior) { 'app\start-exterior.ps1' } else { 'app\server.js' })
$port = if ($exterior) { 8084 } else { 8082 }

function Stop-DetachedExteriorListener($registeredTask, [string]$serverEntry, [int]$listenPort) {
    # The registered exterior action is PowerShell. Task.Stop can finish the
    # wrapper while the Node child keeps serving the previous application.
    if ($registeredTask.State -ne 3 -or $registeredTask.GetInstances(0).Count -ne 0) {
        throw 'Exterior task still has a running instance.'
    }
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
        Where-Object { $_.LocalPort -eq $listenPort })
    if ($listeners.Count -eq 0) { return }
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1') {
        throw 'Unexpected exterior listening address or multiple owners.'
    }
    $ownerId = [int]$listeners[0].OwningProcess
    $owner = Get-Process -Id $ownerId -ErrorAction Stop
    try {
        # Pin the native process handle before checking its command line. A
        # subsequently reused PID must never redirect the stop to a new process.
        $null = $owner.Handle
        $info = Get-CimInstance Win32_Process -Filter "ProcessId=$ownerId" -ErrorAction Stop
        $nodeExe = 'C:\Program Files\nodejs\node.exe'
        $allowed = @('"' + $nodeExe + '" "' + $serverEntry + '"'; '"' + $nodeExe + '" ' + $serverEntry)
        if ($null -eq $info -or $info.ExecutablePath -ine $nodeExe -or $info.CommandLine.Trim() -notin $allowed) {
            throw 'Port owner is not the installed exterior server.'
        }
        if ($registeredTask.State -ne 3 -or $registeredTask.GetInstances(0).Count -ne 0) {
            throw 'Exterior task changed while checking the listener.'
        }
        if (!$owner.HasExited) {
            $owner.Kill()
            if (!$owner.WaitForExit(5000)) { throw 'Exterior listener is still running.' }
        }
    } finally { $owner.Dispose() }
}

# Task Scheduler's COM API does not depend on the CIM provider used by
# Get/Stop/Start-ScheduledTask. Preserve the registered task, identity and triggers.
$scheduler = New-Object -ComObject 'Schedule.Service'
$scheduler.Connect()
$task = $scheduler.GetFolder('\').GetTask($taskName)
$actions = $task.Definition.Actions
if ($actions.Count -ne 1 -or !$actions.Item(1).Arguments.Contains($entry)) {
    throw "Unexpected action for $taskName; refusing to stop another application."
}
if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw "Server entry point missing: $entry" }
$task.Stop(0)
$deadline = (Get-Date).AddSeconds(20)
do {
    $listening = @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() | Where-Object { $_.Port -eq $port }).Count -gt 0
    if (!$listening -and $task.State -ne 4) { break }
    Start-Sleep -Milliseconds 250
} while ((Get-Date) -lt $deadline)
if ($exterior -and $listening -and $task.State -eq 3) {
    Stop-DetachedExteriorListener $task (Join-Path $root 'app\server.js') $port
    $listening = @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() | Where-Object { $_.Port -eq $port }).Count -gt 0
}
if ($listening -or $task.State -eq 4) { throw "$taskName did not stop within 20 seconds." }
[void]$task.Run($null)
Write-Output "SERVER_RESTART_REQUESTED $Edition"
