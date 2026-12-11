@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".git" (
    echo [同步] 正在从远程仓库拉取最新代码...
    git pull
    if errorlevel 1 (
        echo [警告] 自动拉取更新失败（请检查网络或是否未配置 Git 登录），将继续使用本地版本运行。
    ) else (
        echo [同步] 已更新至最新版本！
    )
    echo.
)

echo [启动] 正在运行诗怀雅自动脚本（按 F12 可随时急停）...
python auto_shihuaiya.py
echo.
pause
