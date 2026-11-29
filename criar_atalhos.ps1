# Cria o atalho "X32 Transmissão" na Área de Trabalho e no Menu Iniciar
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ws  = New-Object -ComObject WScript.Shell
$destinos = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))
foreach ($pasta in $destinos) {
    $lnk = $ws.CreateShortcut((Join-Path $pasta 'X32 Transmissão.lnk'))
    $lnk.TargetPath       = Join-Path $dir 'iniciar.bat'
    $lnk.WorkingDirectory = $dir
    $lnk.WindowStyle      = 7      # janela preta minimizada
    $lnk.Description      = 'Painel da mesa X32 da transmissão'
    $lnk.IconLocation     = "$env:SystemRoot\System32\SndVol.exe,0"
    $lnk.Save()
    Write-Host "Atalho criado em: $pasta"
}
