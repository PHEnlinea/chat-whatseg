$ErrorActionPreference = "SilentlyContinue"
foreach ($port in 8010, 3025) {
    $connections = Get-NetTCPConnection -LocalPort $port | Where-Object { $_.OwningProcess -gt 0 }
    if (-not $connections) {
        Write-Host "No hay servidor escuchando en el puerto $port."
        continue
    }

    $connections |
        Select-Object -ExpandProperty OwningProcess -Unique |
        ForEach-Object {
            Stop-Process -Id $_ -Force
            Write-Host "Servidor detenido en puerto $port."
        }
}
