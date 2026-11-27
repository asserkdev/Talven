' ForgeAI VBScript Launcher
' Launches ForgeAI without showing a console window.
' Works with paths containing spaces.
'
' Usage: Double-click ForgeAI.vbs, or create a shortcut to it.

Option Explicit

Dim objShell, objFSO
Dim scriptDir, pythonExe, launchScript, logFile
Dim foundPython, candidates, i

Set objShell = CreateObject("WScript.Shell")
Set objFSO  = CreateObject("Scripting.FileSystemObject")

' Resolve the ForgeAI project root from this script's location.
scriptDir = objFSO.GetParentFolderName(WScript.ScriptFullName)

launchScript = scriptDir & "\launch_forgeai_gui.pyw"
logFile      = scriptDir & "\forgeai_launch.log"

' Verify the launch script exists.
If Not objFSO.FileExists(launchScript) Then
    MsgBox "ForgeAI launch script not found:" & vbCrLf & launchScript & _
           vbCrLf & vbCrLf & "Please reinstall ForgeAI.", _
           vbCritical, "ForgeAI Launch Error"
    WScript.Quit 1
End If

' Search for pythonw.exe in common locations.
foundPython = False
pythonExe   = ""

Dim userProfile
userProfile = objShell.ExpandEnvironmentStrings("%LOCALAPPDATA%")

candidates = Array( _
    userProfile & "\Programs\Python\Python312\pythonw.exe", _
    userProfile & "\Programs\Python\Python313\pythonw.exe", _
    userProfile & "\Programs\Python\Python311\pythonw.exe", _
    userProfile & "\Programs\Python\Python310\pythonw.exe", _
    "pythonw.exe" _
)

For i = 0 To UBound(candidates)
    If objFSO.FileExists(candidates(i)) Then
        pythonExe = candidates(i)
        foundPython = True
        Exit For
    End If
Next

If Not foundPython Then
    ' Fall back to pythonw from PATH.
    On Error Resume Next
    Dim result
    result = objShell.Run("cmd /c where pythonw", 0, True)
    If result = 0 Then
        pythonExe = "pythonw"
        foundPython = True
    End If
    On Error GoTo 0
End If

If Not foundPython Then
    MsgBox "ForgeAI could not find Python." & vbCrLf & _
           "Please install Python 3.10 or later.", _
           vbCritical, "ForgeAI Launch Error"
    WScript.Quit 1
End If

' Change working directory to the ForgeAI project root.
objShell.CurrentDirectory = scriptDir

' Build the command. Quote paths to handle spaces.
Dim command
command = Chr(34) & pythonExe & Chr(34) & " " & Chr(34) & launchScript & Chr(34)

' Write a simple launch log.
On Error Resume Next
Dim logStream
Set logStream = objFSO.OpenTextFile(logFile, 2, True)
logStream.WriteLine Now() & " | Launching ForgeAI"
logStream.WriteLine "Python: " & pythonExe
logStream.WriteLine "Script: " & launchScript
logStream.Close
On Error GoTo 0

' pythonw.exe has no console of its own. Using the normal window style here is
' essential: style 0 hides the actual PyQt desktop window as well.
objShell.Run command, 1, False

Set objShell = Nothing
Set objFSO   = Nothing
