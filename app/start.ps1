$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    throw "还没有虚拟环境。请先在仓库根目录执行：python -m venv .venv；.\.venv\Scripts\python.exe -m pip install -r requirements.txt"
}
$server = Join-Path $PSScriptRoot 'server.py'
Start-Process -FilePath $python -ArgumentList @('"' + $server + '"') -WindowStyle Hidden -WorkingDirectory $root
Write-Output "采集页已启动：http://127.0.0.1:8765/"
