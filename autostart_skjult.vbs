' Starter autostart.bat uden et synligt vindue.
Set fso = CreateObject("Scripting.FileSystemObject")
mappe = fso.GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run "cmd /c """ & mappe & "\autostart.bat""", 0, False
