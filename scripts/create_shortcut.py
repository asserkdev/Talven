"""Create Talven desktop shortcut."""
import pathlib, os, sys, shutil

PROJECT = pathlib.Path("C:/Users/m/OneDrive/Desktop/talven")
DESKTOP = pathlib.Path("C:/Users/m/OneDrive/Desktop")
LAUNCH  = PROJECT / "launch_talven_gui.pyw"
ICON    = PROJECT / "assets" / "talven.ico"

# Find pythonw.exe
local = os.environ.get("LOCALAPPDATA", "")
candidates = [
    pathlib.Path(local) / "Programs" / "Python" / "Python312" / "pythonw.exe",
    pathlib.Path(local) / "Programs" / "Python" / "Python313" / "pythonw.exe",
    pathlib.Path(local) / "Programs" / "Python" / "Python311" / "pythonw.exe",
]
pythonw = next((c for c in candidates if c.exists()), None)
if pythonw is None:
    for name in ("pythonw", "python"):
        found = shutil.which(name)
        if found:
            pythonw = pathlib.Path(found)
            break

print(f"Python: {pythonw}")
print(f"Launch: {LAUNCH}")
print(f"Icon:   {ICON}")

try:
    import win32com.client
    shell = win32com.client.Dispatch("WScript.Shell")
    lnk = DESKTOP / "Talven.lnk"
    sc = shell.CreateShortCut(str(lnk))
    sc.TargetPath = str(pythonw)
    arg = chr(34) + str(LAUNCH) + chr(34)
    sc.Arguments = arg
    sc.WorkingDirectory = str(PROJECT)
    if ICON.exists():
        sc.IconLocation = str(ICON)
    sc.Description = "Talven - Local AI Development Workspace"
    sc.Save()
    print(f"Shortcut created: {lnk}")
except ImportError:
    dst = DESKTOP / "Talven.vbs"
    shutil.copy2(str(PROJECT / "Talven.vbs"), str(dst))
    print(f"Copied VBS launcher to desktop: {dst}")
