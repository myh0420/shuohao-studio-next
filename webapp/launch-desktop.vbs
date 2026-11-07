' launch-desktop.vbs
' NOTE: ASCII-only comments. WScript reads .vbs as ANSI/GBK, so UTF-8 Chinese
'       comments become mojibake; keep everything here plain ASCII.
' Start Electron detached: style 1 = SW_NORMAL shows the BrowserWindow,
' False = do not wait, so the calling bat exits while the GUI stays alive.
' Style 0 (SW_HIDE) hides the Electron main window too: process alive but no
' window appears. Do not add --enable-logging=stderr: it attaches the parent
' console, so closing cmd kills the desktop and Chinese output turns to mojibake.
' App logs go to the .electron-logs/ folder (sibling of the repo) with UTF-8 BOM.

Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
electronDir = fso.BuildPath(scriptDir, "electron")
electronExe = fso.BuildPath(electronDir, "node_modules\electron\dist\electron.exe")

Set ws = CreateObject("WScript.Shell")
' Remove inherited ELECTRON_RUN_AS_NODE. If present, Electron runs main.js as
' plain Node, app is undefined, and the process dies immediately. The bat also
' clears it; this keeps the vbs safe when launched on its own.
On Error Resume Next
ws.Environment("Process").Remove "ELECTRON_RUN_AS_NODE"
On Error GoTo 0

ws.CurrentDirectory = electronDir
ws.Run """" & electronExe & """ .", 1, False
