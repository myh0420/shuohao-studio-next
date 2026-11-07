@echo off
rem 解释器不硬编码本机路径：优先用环境变量 SHUOHAO_PYTHON，否则退回 PATH 的 python。
if defined SHUOHAO_PYTHON (set "PY=%SHUOHAO_PYTHON%") else (set "PY=python")
set "ADAPTER=%~dp0agnes_charrefs_adapter.py"
"%PY%" "%ADAPTER%" %*
