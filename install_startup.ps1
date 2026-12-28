# Adds/removes an "M18 Deck" shortcut in your Startup folder so the service starts at logon.
#   powershell -ExecutionPolicy Bypass -File install_startup.ps1          (install)
#   powershell -ExecutionPolicy Bypass -File install_startup.ps1 -Remove  (uninstall)
param([switch]$Remove)
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'M18 Deck.lnk'
if ($Remove) { Remove-Item $lnk -ErrorAction SilentlyContinue; "Removed $lnk"; return }
$pyw = (Get-Command pythonw.exe -ErrorAction Stop).Source
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = '"' + (Join-Path $here 'run.pyw') + '"'
$s.WorkingDirectory = $here
$s.Description = 'M18 Deck stream dock service'
$s.Save()
"Installed $lnk -> $pyw run.pyw"
