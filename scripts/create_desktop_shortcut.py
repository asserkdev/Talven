"""
Create a Windows desktop shortcut for ForgeAI.
Uses Windows Script Host COM object — no extra dependencies needed.
"""
import os
import sys
import pathlib

def create_shortcut():
    project_root = pathlib.Path(__file__).resolve().parent.parent
    desktop = pathlib.Path(os.path.expanduser("~")) / "Desktop"

    # Find pythonw.exe
    candidates = [
        pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python312" / "pythonw.exe",
        pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python313" / "pythonw.exe",
        pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python311" / "pythonw.exe",
        pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python310" / "pythonw.exe",
    ]
    pythonw = None
    for c in candidates:
        if c.exists():
            pythonw = c
            break
    if pythonw is None:
        import shutil
        found = shutil.which("pythonw")
        if found:
            pythonw = pathlib.Path(found)
        else:
            found = shutil.which("python")
            if found:
                pythonw = pathlib.Path(found)

    if pythonw is None:
        print("ERROR: could not find Python executable")
        sys.exit(1)

    launch_script = project_root / "launch_forgeai_gui.pyw"
    icon_path      = project_root / "assets" / "forgeai.ico"
    shortcut_path  = desktop / "ForgeAI.lnk"

    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortCut(str(shortcut_path))
        shortcut.TargetPath      = str(pythonw)
        shortcut.Arguments       = f'"{launch_script}"'
        shortcut.WorkingDirectory = str(project_root)
        shortcut.IconLocation    = str(icon_path)
        shortcut.Description     = "ForgeAI — Local AI Development Workspace"
        shortcut.Save()
        print(f"Created shortcut: {shortcut_path}")
        return
    except ImportError:
        pass

    # Fallback: create a .vbs launcher on the desktop that calls our ForgeAI.vbs
    vbs_launcher = project_root / "ForgeAI.vbs"
    desktop_vbs  = desktop / "ForgeAI.vbs"

    try:
        import shutil
        shutil.copy2(str(vbs_launcher), str(desktop_vbs))
        print(f"Copied VBS launcher to desktop: {desktop_vbs}")
    except Exception as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)

if __name__ == "__main__":
    create_shortcut()
