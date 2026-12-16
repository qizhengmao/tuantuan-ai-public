#define AppName "团团 AI 公开版"
#define AppVersion "0.3.0"
#ifndef AppDist
#define AppDist "..\dist_tuantuan_voice\工作台"
#endif
#define AppExeName "工作台.exe"
; A running frozen app may still lazy-load modules from its own executable.
; Install a release alongside the previous one without touching its files.
#define ProgramDir "{app}\versions\" + AppVersion

[Setup]
AppId={{927185E4-47D8-42A8-9AD2-E48E29FADBB9}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=团团 AI 公开版
DefaultDirName={localappdata}\Programs\TuantuanPublic
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\release
OutputBaseFilename=TuantuanPublic-{#AppVersion}-Windows-x64-Setup
Compression=lzma2/normal
LZMANumBlockThreads=3
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\pet-icon.ico
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={#ProgramDir}\{#AppExeName}
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} 安装程序

[Languages]
#if FileExists("..\output\packaging-cache\ChineseSimplified.isl")
Name: "zhcn"; MessagesFile: "..\output\packaging-cache\ChineseSimplified.isl"
#endif
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#AppDist}\*"; DestDir: "{#ProgramDir}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{#ProgramDir}\{#AppExeName}"
Name: "{autoprograms}\团团 AI 公开版 工作台"; Filename: "{#ProgramDir}\{#AppExeName}"; Parameters: "--workbench"
Name: "{autodesktop}\{#AppName}"; Filename: "{#ProgramDir}\{#AppExeName}"; Tasks: desktopicon

[Tasks]
Name: "autostart"; Description: "登录 Windows 时自动启动团团桌宠"; GroupDescription: "启动选项"
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: unchecked

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "TuantuanPublic"; ValueData: """{#ProgramDir}\{#AppExeName}"""; Tasks: autostart

[Code]
procedure RemoveOwnedLoginEntry;
var
  Current: String;
begin
  if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'TuantuanPublic', Current) and
    ((CompareText(Current, '"' + ExpandConstant('{#ProgramDir}\{#AppExeName}') + '"') = 0) or
     (CompareText(Current, '"' + ExpandConstant('{app}\{#AppExeName}') + '"') = 0) or
     (CompareText(Copy(Current, 1, Length(ExpandConstant('"{app}\versions\'))),
        ExpandConstant('"{app}\versions\')) = 0) and
     (CompareText(ExtractFileName(RemoveQuotes(Current)), '{#AppExeName}') = 0)) then
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'TuantuanPublic');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not WizardIsTaskSelected('autostart') then
    RemoveOwnedLoginEntry;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    RemoveOwnedLoginEntry;
end;

[Run]
Filename: "{#ProgramDir}\{#AppExeName}"; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent
