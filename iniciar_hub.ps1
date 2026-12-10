# Script unificado para iniciar o Achadinhos Hub + Ponte Local WhatsApp (+ Motor 24h opcional)
param(
    [switch]$IncluirMotorLoop
)

$ErrorActionPreference = "Stop"
$Raiz = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Raiz

Write-Host "===============================================" -ForegroundColor Cyan
Write-Host " ⚡ Achadinhos Hub · Inicializador Completo" -ForegroundColor Cyan
Write-Host "===============================================" -ForegroundColor Cyan

# 1. Inicia a Ponte Local de WhatsApp (127.0.0.1:3001) em segundo plano
Write-Host "[1/2] Iniciando Ponte WhatsApp (127.0.0.1:3001)..." -ForegroundColor Green
Start-Process -FilePath "node" -ArgumentList "whatsapp_bridge/server.js" -WorkingDirectory $Raiz -WindowStyle Minimized

# 2. Opcional: Loop contínuo do Motor 24h
if ($IncluirMotorLoop) {
    Write-Host "[Extra] Iniciando loop contínuo do Motor 24h (intervalo 60s)..." -ForegroundColor Yellow
    Start-Process -FilePath ".\.venv\Scripts\python.exe" -ArgumentList "manage.py rodar_motor --executar --intervalo-ciclo 60" -WorkingDirectory $Raiz -WindowStyle Minimized
}

# 3. Inicia o servidor web do Achadinhos Hub
Write-Host "[2/2] Subindo Achadinhos Hub em http://127.0.0.1:8000/hub/ ..." -ForegroundColor Green
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
