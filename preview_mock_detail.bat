@echo off
chcp 65001 >nul
cd /d "%~dp0"
"E:\00_工作\8.课题\5下承式钢箱系杆拱桥整体顶推施工关键技术研究\临时支墩生成软件\.venv\Scripts\python.exe" scripts\preview_scheme_detail_mock.py %*
if errorlevel 1 pause
