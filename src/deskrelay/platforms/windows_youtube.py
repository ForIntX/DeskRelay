"""Read-only UI Automation lookup in visible Edge or Chrome windows."""

import json
import subprocess
from pathlib import Path
from threading import Event, Timer

from ..core.environment import external_env, external_program

# Keep browser data out of the command line. Only return an ID and player
# attributes for an exact title on a YouTube watch page, never the full URL.
_QUERY = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$A = [Windows.Automation.AutomationElement]
$C = [Windows.Automation.ControlType]
$all = [Windows.Automation.TreeScope]::Descendants
function Eq($p,$v) { New-Object Windows.Automation.PropertyCondition $p,$v }
function Read-Player {
$ids = @(Get-Process -Name $env:DR_BROWSER -ErrorAction SilentlyContinue |
    ForEach-Object { $_.Id })
$windows = $A::RootElement.FindAll([Windows.Automation.TreeScope]::Children,
    (Eq $A::ClassNameProperty 'Chrome_WidgetWin_1'))
foreach ($win in $windows) {
    if ($win.Current.ProcessId -notin $ids) { continue }
    $doc = $win.FindFirst($all, (Eq $A::ControlTypeProperty $C::Document))
    if (!$doc) { continue }
    $title = $doc.Current.Name -replace '^\(\d+\) ', ''
    if ($title -cne ($env:DR_TITLE + ' - YouTube')) { continue }
    $url = $doc.GetCurrentPropertyValue([Windows.Automation.ValuePattern]::ValueProperty)
    $pattern = $null
    if (!$url -and $doc.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
        $url = $pattern.Current.Value
    }
    if ($url -cnotmatch '^https://www\.youtube\.com/watch\?') { continue }
    $video = [regex]::Matches(($url -split '#')[0], '[?&]v=([^&]*)')
    if ($video.Count -ne 1) { continue }
    $id = $video[0].Groups[1].Value
    if ($id -cnotmatch '^[A-Za-z0-9_-]{11}$') { continue }
    $player = $doc.FindFirst($all, (Eq $A::AutomationIdProperty 'movie_player'))
    if (!$player) { return $null }
    $key = @($win.Current.ProcessId, $win.Current.NativeWindowHandle,
        ($doc.GetRuntimeId() -join '.'), ($player.GetRuntimeId() -join '.')) -join '/'
    $slider = $player.FindFirst($all, (Eq $A::ControlTypeProperty $C::Slider))
    $pos = $null
    $max = $null
    $range = $null
    if ($slider -and ($slider.Current.ClassName -split ' ') -contains 'ytp-progress-bar' -and
        $slider.TryGetCurrentPattern([Windows.Automation.RangeValuePattern]::Pattern, [ref]$range)) {
        $pos = $range.Current.Value
        $max = $range.Current.Maximum
    }
    @{key=$key; video=$id; classes=$player.Current.ClassName; pos=$pos; max=$max}
}
}
while ([Console]::ReadLine() -eq 'sample') {
    $rows = @(Read-Player)
    if ($rows.Count -eq 1 -and $rows[0]) {
        [Console]::WriteLine(($rows[0] | ConvertTo-Json -Compress))
    } else {
        [Console]::WriteLine('null')
    }
}
"""


class Reader:
    """One idle helper per bound session. Only read on an explicit request."""

    def __init__(self):
        self.process = None
        self.slider = None
        self.closed = Event()

    def start(self, browser, title):
        # Windows normalizes keys to uppercase in the copied dictionary.
        env = external_env()
        env.update(DR_BROWSER=browser, DR_TITLE=title)
        shell = Path(env["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        with external_program():
            self.process = subprocess.Popen(
                [str(shell), "-NoProfile", "-NonInteractive", "-Command", _QUERY],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
                env=env,
            )

    def close(self):
        self.closed.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def __call__(self, browser, selection):
        if self.closed.is_set():
            return None
        cold = self.process is None
        if cold:
            self.start(browser, selection.title)
        proc = self.process
        if self.closed.is_set():
            self.close()
            return None
        # Startup can be slow on a VM. Binding runs separately from media
        # sampling. At the end we only allow a short, already warm lookup.
        timeout = Timer(45 if cold else 3, self.close)
        timeout.start()
        try:
            proc.stdin.write(b"sample\n")
            proc.stdin.flush()
            line = proc.stdout.readline(16384)
            if not line:
                raise subprocess.CalledProcessError(proc.wait(timeout=1), "UIAutomation")
            row = json.loads(line)
        finally:
            timeout.cancel()
        if not row or self.closed.is_set():
            return None
        video = selection.match(
            "https://www.youtube.com/watch?v=" + row["video"], selection.title + " - YouTube"
        )
        self.slider = (row.get("pos"), row.get("max"))
        if video and row["key"]:
            return ((row["key"], video), row["classes"])
        return None
