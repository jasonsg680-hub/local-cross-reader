' Launch local speech services as independent, hidden Windows processes.
' Pure ASCII (WSH reads ANSI). Services run as normal system processes and
' survive after WorkBuddy / any agent session closes.
Set ws = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

root = fso.GetParentFolderName(WScript.ScriptFullName)              ' ...\dist\windows
proj = fso.GetParentFolderName(fso.GetParentFolderName(root))       ' project root
prof = ws.ExpandEnvironmentStrings("%USERPROFILE%")

' Find a usable pythonw.exe. Never rely on one hard-coded build path:
' other PCs install plain Python (what deploy_model.bat prepares), so probe
' several known locations, then walk PATH. Return "" if none found.
Function FindPythonw()
  Dim cands, i, dirs, d, exe
  cands = Array( _
    proj & "\runtime_portable\Python\pythonw.exe", _
    proj & "\runtime\pythonw.exe", _
    prof & "\.workbuddy\binaries\python\versions\3.13.12\pythonw.exe", _
    prof & "\.workbuddy\binaries\python\envs\default\Scripts\pythonw.exe", _
    proj & "\ai-voice\GPT-SoVITS-v5\GPT-SoVITS-v5-20261006\runtime\pythonw.exe" )
  For i = 0 To UBound(cands)
    If fso.FileExists(cands(i)) Then
      FindPythonw = cands(i)
      Exit Function
    End If
  Next
  ' Walk every directory on PATH for pythonw.exe, then python.exe.
  dirs = Split(ws.ExpandEnvironmentStrings("%PATH%"), ";")
  For Each exe In Array("pythonw.exe", "python.exe")
    For Each d In dirs
      If Trim(d) <> "" Then
        If fso.FileExists(Trim(d) & "\" & exe) Then
          FindPythonw = Trim(d) & "\" & exe
          Exit Function
        End If
      End If
    Next
  Next
  FindPythonw = ""
End Function

' ---- 8766: local AI speech (Kokoro + GPT forwarding) ----
' Health endpoint returns 200, safe for a "already running" probe.
s8766 = root & "\tts\tts_server.py"
running8766 = False
On Error Resume Next
Set http = CreateObject("MSXML2.XMLHTTP")
http.Open "GET", "http://127.0.0.1:8766/health", False
http.Send
running8766 = (http.Status = 200)
On Error GoTo 0
If Not running8766 Then
  pyw = FindPythonw()
  If pyw <> "" And fso.FileExists(s8766) Then
    ws.CurrentDirectory = root & "\tts"
    ws.Run """" & pyw & """ """ & s8766 & """ --port 8766", 0, False
  End If
End If

' ---- 9880: GPT-SoVITS (Uma Musume / Tang Yuge / Manbo voices) ----
' launch_api.py does its own port check, log redirection and child supervision.
pkg = proj & "\ai-voice\GPT-SoVITS-v5\GPT-SoVITS-v5-20261006"
gpy = pkg & "\runtime\python.exe"
laun = pkg & "\launch_api.py"
If fso.FileExists(gpy) And fso.FileExists(laun) Then
  ws.CurrentDirectory = pkg
  ws.Run """" & gpy & """ -I launch_api.py", 0, False
End If
