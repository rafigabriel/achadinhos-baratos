# Script unificado para iniciar o Achadinhos Hub + Ponte Local WhatsApp (+ Motor 24h opcional)
param(
    [switch]$IncluirMotorLoop
)

$ErrorActionPreference = "Stop"
$Raiz = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Raiz

Write-Host "===============================================" -ForegroundColor Cyan
Write-Host " Achadinhos Hub" -ForegroundColor Cyan
Write-Host "===============================================" -ForegroundColor Cyan

# Opcional: loop contínuo do Motor 24h.
if ($IncluirMotorLoop) {
    Write-Host "[Extra] Iniciando loop contínuo do Motor 24h (intervalo 60s)..." -ForegroundColor Yellow
    Start-Process -FilePath ".\.venv\Scripts\python.exe" -ArgumentList "manage.py rodar_motor --executar --intervalo-ciclo 60" -WorkingDirectory $Raiz -WindowStyle Hidden
}

# runserver também inicia a ponte do WhatsApp.
Write-Host "Abrindo o Achadinhos Hub em http://127.0.0.1:8000/hub/ ..." -ForegroundColor Green
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
