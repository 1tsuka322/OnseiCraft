@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 优先使用指定解释器，否则使用 PATH 中的 Python。
set "PY=%KIKOERU_PYTHON%"
if not defined PY set "PY=python"

echo [OnseiCraft] 解释器：%PY%
"%PY%" "%~dp0main.py" %*
if errorlevel 1 (
  echo.
  echo 启动失败。上面是错误信息；按任意键关闭。
  pause >nul
)
