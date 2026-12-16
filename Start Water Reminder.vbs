' Water Reminder launcher - starts the app in the background with no console window.
Option Explicit
Dim shell, fso, here, script, cmd

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
script = fso.BuildPath(here, "water_reminder.py")
shell.CurrentDirectory = here

If Not fso.FileExists(script) Then
    MsgBox "water_reminder.py was not found next to this launcher.", 16, "Water Reminder"
    WScript.Quit 1
End If

On Error Resume Next
shell.Run "pythonw.exe """ & script & """", 0, False
If Err.Number <> 0 Then
    Err.Clear
    shell.Run "pyw.exe """ & script & """", 0, False
End If
If Err.Number <> 0 Then
    Err.Clear
    MsgBox "Python could not be started." & vbCrLf & vbCrLf & _
           "Install Python 3.10 or newer from python.org (tick 'Add python.exe to PATH')," & vbCrLf & _
           "or run:  pythonw water_reminder.py", 16, "Water Reminder"
End If
