' Use the same interpreter selection and working directory as the visible launcher.
Set files = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = files.GetParentFolderName(WScript.ScriptFullName)
shell.Run "cmd /c start_server.bat", 0, False
