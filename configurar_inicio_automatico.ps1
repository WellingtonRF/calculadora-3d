<#
.SYNOPSIS
Configura (ou remove) a inicialização automática do servidor da Plataforma 3D
no logon do Windows, usando o Agendador de Tarefas (Task Scheduler).

.EXAMPLE
  .\configurar_inicio_automatico.ps1 -Acao Instalar
  .\configurar_inicio_automatico.ps1 -Acao Remover
  .\configurar_inicio_automatico.ps1 -Acao LiberarFirewall
#>
param(
    [ValidateSet("Instalar", "Remover", "Status", "LiberarFirewall")]
    [string]$Acao = "Status",
    [int]$Porta = 8080
)

$TaskName = "Plataforma3D_ServidorLocal"
$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ScriptPy = Join-Path $BaseDir "plataforma_3d_server.py"
$PythonExe = (Get-Command python).Source

if ($Acao -eq "Instalar") {
    $Action = New-ScheduledTaskAction -Execute $PythonExe `
        -Argument "`"$ScriptPy`" --host 0.0.0.0 --porta $Porta --no-browser" `
        -WorkingDirectory $BaseDir
    $Trigger = New-ScheduledTaskTrigger -AtLogOn
    $Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Description "Servidor local da Plataforma 3D Inteligente com Ollama" -Force | Out-Null
    Write-Host "[OK] Inicializacao automatica configurada: tarefa '$TaskName' (porta $Porta)." -ForegroundColor Green
}
elseif ($Acao -eq "Remover") {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] Tarefa '$TaskName' removida." -ForegroundColor Yellow
}
elseif ($Acao -eq "LiberarFirewall") {
    # Requer PowerShell como Administrador para abrir a porta na rede Privada (LAN)
    New-NetFirewallRule -DisplayName "Plataforma 3D Local (Porta $Porta)" -Direction Inbound -Protocol TCP -LocalPort $Porta -Profile Private -Action Allow -ErrorAction Stop | Out-Null
    Write-Host "[OK] Regra de firewall criada para rede Privada (LAN) na porta $Porta." -ForegroundColor Green
}
else {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t) {
        Write-Host "Tarefa '$TaskName': $($t.State)" -ForegroundColor Cyan
    } else {
        Write-Host "Tarefa '$TaskName' nao esta instalada. Execute: .\configurar_inicio_automatico.ps1 -Acao Instalar" -ForegroundColor Yellow
    }
}
