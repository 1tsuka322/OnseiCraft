"""Shared application branding for the title bar and window manager."""
import sys
from pathlib import Path

from PySide6.QtGui import QIcon

ASSETS = Path(__file__).resolve().with_name("assets")
WAVE_LOGO = ASSETS / "onseicraft-wave.svg"
APP_ICON = ASSETS / "onseicraft-wave.ico"
APP_USER_MODEL_ID = "OnseiCraft.Studio"


def set_windows_app_id():
    if sys.platform == "win32":
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)


def application_icon():
    return QIcon(str(APP_ICON))
