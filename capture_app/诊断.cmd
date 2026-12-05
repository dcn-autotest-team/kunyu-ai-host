@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ================= 鲲语外挂采集器诊断 =================
echo [1] 系统与目录
echo 目录：%~dp0
ver
echo.
echo [2] Python 检测
where py 2>nul && py -3 --version 2>&1
where python 2>nul && python --version 2>&1
if exist ".venv\Scripts\python.exe" ( ".venv\Scripts\python.exe" --version 2>&1 )
echo.
echo [3] 依赖检查（虚拟环境）
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import numpy, soundcard, websockets; print('numpy', numpy.__version__); print('soundcard ok'); print('websockets ok')" 2>&1
) else (
    echo 未创建 .venv，请先运行 start.cmd
)
if exist "install.log" (
    echo.
    echo [4] 最近安装日志（install.log）
    type "install.log"
)
echo.
echo [5] 音频设备枚举
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "%~dp0capture_app.py" --list-devices > "%~dp0devices.log" 2>&1
    type "%~dp0devices.log"
) else (
    echo 未创建 .venv，跳过设备枚举
)
echo.
echo ================= 诊断结束 =================
pause
