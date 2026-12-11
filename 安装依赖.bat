@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/2] 正在检查 Python 环境...
python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先前往 python.org 安装 Python 3.10+（安装时勾选 Add Python to PATH）
    pause
    exit /b 1
)

echo [2/2] 正在使用国内镜像源安装依赖包...
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络或手动执行：pip install -r requirements.txt
    pause
    exit /b 1
)

echo.
echo [完成] 依赖安装成功！平时使用请直接右键“以管理员身份运行”【更新并运行.bat】。
pause
