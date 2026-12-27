Option Explicit
Dim fso, shell, root, launcher, python
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)
launcher = fso.BuildPath(root, "start.cmd")
python = fso.BuildPath(root, ".venv-runtime\Scripts\python.exe")
If Not fso.FileExists(launcher) Then
  MsgBox "SongScope start.cmd is missing.", 16, "SongScope"
  WScript.Quit 1
End If
If Not fso.FileExists(python) Then
  MsgBox "Python environment is missing. Run setup.cmd first.", 16, "SongScope"
  WScript.Quit 1
End If
shell.CurrentDirectory = root
shell.Run """" & launcher & """ hidden", 0, False
