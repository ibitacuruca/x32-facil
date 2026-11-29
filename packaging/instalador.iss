; Instalador do X32 Fácil (Inno Setup 6)
; Compilar (na raiz do repositório, depois do PyInstaller):
;   iscc /DAppVer=1.0.0 packaging\instalador.iss

#ifndef AppVer
  #define AppVer "0.0.0-dev"
#endif
#ifndef AppVerNum
  #define AppVerNum "0.0.0"
#endif

[Setup]
AppId={{8F3C2A51-6B7E-4E1D-9A0C-32F4D0E5A932}
AppName=X32 Fácil
AppVersion={#AppVer}
AppVerName=X32 Fácil {#AppVer}
AppPublisher=Igreja Batista Itacuruçá
DefaultDirName={autopf}\X32 Facil
DefaultGroupName=X32 Fácil
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\Output
OutputBaseFilename=X32Facil-Instalador-{#AppVer}
SetupIconFile=icone.ico
UninstallDisplayIcon={app}\X32Facil.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
VersionInfoVersion={#AppVerNum}
VersionInfoCompany=Igreja Batista Itacuruçá
VersionInfoDescription=Instalador do X32 Fácil
VersionInfoProductName=X32 Fácil

[Languages]
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"
Name: "firewall"; Description: "Liberar no Firewall do Windows (para abrir o painel no tablet/celular e achar a mesa na rede)"

[Files]
Source: "..\dist\X32Facil\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Dirs]
; a configuração fica aqui e não é apagada ao atualizar ou desinstalar
Name: "{userappdata}\X32 Facil"

[Icons]
Name: "{group}\X32 Fácil"; Filename: "{app}\X32Facil.exe"; WorkingDir: "{app}"
Name: "{group}\X32 Fácil (modo treino, sem mesa)"; Filename: "{app}\X32Facil.exe"; Parameters: "--simular"; WorkingDir: "{app}"
Name: "{group}\Pasta da configuração"; Filename: "{userappdata}\X32 Facil"
Name: "{group}\Desinstalar X32 Fácil"; Filename: "{uninstallexe}"
Name: "{autodesktop}\X32 Fácil"; Filename: "{app}\X32Facil.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""X32 Facil"""; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""X32 Facil"" dir=in action=allow program=""{app}\X32Facil.exe"" enable=yes"; Flags: runhidden; Tasks: firewall
Filename: "{app}\X32Facil.exe"; Description: "Abrir o X32 Fácil agora"; Flags: postinstall nowait skipifsilent unchecked
; atualização automática (instalador rodando em modo silencioso): reabre o programa como o usuário normal
Filename: "{app}\X32Facil.exe"; Flags: nowait skipifnotsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""X32 Facil"""; Flags: runhidden; RunOnceId: "RemoverFirewall"
