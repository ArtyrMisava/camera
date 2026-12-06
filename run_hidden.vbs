' Запускает chess-assist без окна консоли.
' Двойной клик по этому файлу — подсказки появятся сами.
Dim fso, sh, folder
Set fso = CreateObject("Scripting.FileSystemObject")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = folder
' 0 = скрытое окно консоли; при первом запуске лучше start.bat, чтобы видеть установку
sh.Run """" & folder & "\start.bat""", 0, False
