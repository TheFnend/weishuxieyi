@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".git" (
    echo [同步] 正在检查 GitHub 最新更新...
    git pull
    if errorlevel 1 (
        echo [警告] 自动拉取更新失败，将继续使用本地版本打开控制台。
    )
    echo.
)

echo [启动] 正在打开卫戍协议自动化可视化控制台...
python app_gui.py
if errorlevel 1 (
    echo.
    echo [错误] 界面启动失败，请确认已运行【安装依赖.bat】！
    pause
)
