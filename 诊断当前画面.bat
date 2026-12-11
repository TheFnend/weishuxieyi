@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [诊断] 正在抓取当前游戏画面并分析各部位识别分数（不会移动或点击鼠标）...
echo.
python auto_shihuaiya.py --live-test
echo.
echo [提示] 如果出现识别失败，请查看当前目录生成的 live_debug.png 以及上方打印的分数！
pause
