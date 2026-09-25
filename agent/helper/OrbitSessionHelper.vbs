' OrbitSessionHelper.vbs - starts OrbitSessionHelper.ps1 with no visible window.
' (powershell.exe -WindowStyle Hidden alone still flashes a console window at logon.)
Option Explicit
Dim sh, fso, dir
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.Run "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\OrbitSessionHelper.ps1""", 0, False
