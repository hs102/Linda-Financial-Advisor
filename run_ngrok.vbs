Set objShell = CreateObject("WScript.Shell")
Set objFSO = CreateObject("Scripting.FileSystemObject")

lindeDir = "C:\Users\Mrher\code\Linda-Financial-Advisor"
batchFile = lindeDir & "\start_ngrok.bat"

' Set working directory before running
objShell.CurrentDirectory = lindeDir

' Run batch file with visible window for debugging
objShell.Run batchFile, 1, False
