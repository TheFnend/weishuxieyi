@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "msg="
set /p msg=请输入本次更新说明（直接回车默认 update）: 
if "%msg%"=="" set msg=update

echo.
echo [1/3] 正在暂存修改...
git add .

echo [2/3] 正在提交到本地仓库...
git commit -m "%msg%"

echo [3/3] 正在推送到 GitHub...
git push
if errorlevel 1 (
    echo.
    echo [错误] 推送失败，请检查网络连接或是否已关联 GitHub 远程仓库！
) else (
    echo.
    echo [完成] 已成功推送到 GitHub，朋友现在可以运行【更新并运行.bat】同步了！
)
pause
