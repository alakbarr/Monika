; Monika Trading System - Tauri v2 NSIS Installer Hooks (S4-B)
; Implements 1-Screen Setup (Trial/Full + Local/VPS/Remote-Only),
; VC_redist x64 auto-install (G31), pre-install process stop (G39),
; silent update tier preservation, and data-safe Uninstall (G9/G40).

!include "nsDialogs.nsh"
!include "LogicLib.nsh"

!ifndef WS_GROUP
  !define WS_GROUP 0x00020000
!endif

Var MonikaOptDialog
Var RadioTierTrial
Var RadioTierFull
Var RadioModeLocal
Var RadioModeVps
Var RadioModeRemote

Var MonikaTierValue
Var MonikaModeValue
Var MonikaTierExplicit
Var MonikaModeExplicit

Var UninstDialog
Var UninstCheckDeleteData
Var UninstDeleteData

; Parse `--` or `/KEY=val` case-insensitively from $CMDLINE without colliding with installer.nsi FileFunc macros.
Function MonikaApplyCmdlineArgs
  StrCpy $MonikaTierValue "trial"
  StrCpy $MonikaModeValue "local"
  StrCpy $MonikaTierExplicit "0"
  StrCpy $MonikaModeExplicit "0"

  ; Check /TIER=full or /TIER=trial in $CMDLINE
  StrCpy $0 $CMDLINE
  StrLen $1 $0
  StrCpy $2 0
  ${While} $2 < $1
    StrCpy $3 $0 10 $2
    ${If} $3 == "/TIER=full"
      StrCpy $MonikaTierValue "full"
      StrCpy $MonikaTierExplicit "1"
    ${EndIf}
    StrCpy $3 $0 11 $2
    ${If} $3 == "/TIER=trial"
      StrCpy $MonikaTierValue "trial"
      StrCpy $MonikaTierExplicit "1"
    ${EndIf}
    StrCpy $3 $0 11 $2
    ${If} $3 == "/MODE=local"
      StrCpy $MonikaModeValue "local"
      StrCpy $MonikaModeExplicit "1"
    ${EndIf}
    StrCpy $3 $0 9 $2
    ${If} $3 == "/MODE=vps"
      StrCpy $MonikaModeValue "vps"
      StrCpy $MonikaModeExplicit "1"
    ${EndIf}
    StrCpy $3 $0 17 $2
    ${If} $3 == "/MODE=remote_only"
      StrCpy $MonikaModeValue "remote_only"
      StrCpy $MonikaModeExplicit "1"
    ${EndIf}
    IntOp $2 $2 + 1
  ${EndWhile}
FunctionEnd

Function MonikaWriteMarkerFile
  Exch $1 ; content
  Exch
  Exch $0 ; path
  FileOpen $2 $0 w
  ${If} $2 != ""
    FileWrite $2 $1
    FileClose $2
  ${EndIf}
  Pop $0
  Pop $1
FunctionEnd

Page custom MonikaOptionsPageCreate MonikaOptionsPageLeave
UninstPage custom un.MonikaDataPageCreate un.MonikaDataPageLeave

Function MonikaOptionsPageCreate
  ${If} ${Silent}
    Abort
  ${EndIf}

  Call MonikaApplyCmdlineArgs
  !insertmacro MUI_HEADER_TEXT "Pengaturan Monika Trading" "Pilih paket dan mode penempatan dalam satu layar."

  nsDialogs::Create 1018
  Pop $MonikaOptDialog
  ${If} $MonikaOptDialog == error
    Abort
  ${EndIf}

  ${NSD_CreateGroupBox} 0u 0u 100% 56u "1. Paket Instalasi"
  Pop $0

  ${NSD_CreateRadioButton} 10u 14u 90% 12u "Trial (SQLite zero-config, Paper Trading aman, gratis penuh)"
  Pop $RadioTierTrial
  ${NSD_AddStyle} $RadioTierTrial ${WS_GROUP}

  ${NSD_CreateRadioButton} 10u 32u 90% 12u "Full (PostgreSQL 16 + pgvector, siap VPS 24/7 & Hybrid Sync)"
  Pop $RadioTierFull

  ${If} $MonikaTierValue == "full"
    ${NSD_Check} $RadioTierFull
  ${Else}
    ${NSD_Check} $RadioTierTrial
  ${EndIf}

  ${NSD_CreateGroupBox} 0u 64u 100% 72u "2. Mode Penempatan"
  Pop $0

  ${NSD_CreateRadioButton} 10u 78u 90% 12u "PC Lokal (Jalankan engine Monika langsung di komputer ini)"
  Pop $RadioModeLocal
  ${NSD_AddStyle} $RadioModeLocal ${WS_GROUP}

  ${NSD_CreateRadioButton} 10u 96u 90% 12u "VPS 24/7 (Optimasi server & autostart sesi interaktif MT5)"
  Pop $RadioModeVps

  ${NSD_CreateRadioButton} 10u 114u 90% 12u "Remote Saja (Aplikasi kontrol ringan terhubung ke VPS Anda)"
  Pop $RadioModeRemote

  ${If} $MonikaModeValue == "vps"
    ${NSD_Check} $RadioModeVps
  ${ElseIf} $MonikaModeValue == "remote_only"
    ${NSD_Check} $RadioModeRemote
  ${Else}
    ${NSD_Check} $RadioModeLocal
  ${EndIf}

  nsDialogs::Show
FunctionEnd

Function MonikaOptionsPageLeave
  ${NSD_GetState} $RadioTierFull $0
  ${If} $0 == ${BST_CHECKED}
    StrCpy $MonikaTierValue "full"
  ${Else}
    StrCpy $MonikaTierValue "trial"
  ${EndIf}
  StrCpy $MonikaTierExplicit "1"

  ${NSD_GetState} $RadioModeVps $0
  ${NSD_GetState} $RadioModeRemote $1
  ${If} $0 == ${BST_CHECKED}
    StrCpy $MonikaModeValue "vps"
  ${ElseIf} $1 == ${BST_CHECKED}
    StrCpy $MonikaModeValue "remote_only"
  ${Else}
    StrCpy $MonikaModeValue "local"
  ${EndIf}
  StrCpy $MonikaModeExplicit "1"
FunctionEnd

Function un.MonikaDataPageCreate
  StrCpy $UninstDeleteData "0"
  ${If} ${Silent}
    Abort
  ${EndIf}

  !insertmacro MUI_HEADER_TEXT "Data Trading Pengguna" "Data trading & database Anda aman secara default."

  nsDialogs::Create 1018
  Pop $UninstDialog
  ${If} $UninstDialog == error
    Abort
  ${EndIf}

  ${NSD_CreateLabel} 0u 0u 100% 30u "Secara default, uninstall hanya menghapus folder program Monika dan tetap menjaga seluruh riwayat trading, konfigurasi, serta database di %LOCALAPPDATA%\Monika tetap utuh."
  Pop $0

  ${NSD_CreateCheckbox} 0u 38u 100% 14u "Hapus semua data & riwayat trading (%LOCALAPPDATA%\Monika)"
  Pop $UninstCheckDeleteData

  nsDialogs::Show
FunctionEnd

Function un.MonikaDataPageLeave
  ${NSD_GetState} $UninstCheckDeleteData $0
  ${If} $0 == ${BST_CHECKED}
    StrCpy $UninstDeleteData "1"
  ${Else}
    StrCpy $UninstDeleteData "0"
  ${EndIf}
FunctionEnd

!macro MonikaStopActiveProcesses
  DetailPrint "Stopping active Monika & bundled PostgreSQL processes..."
  IfFileExists "$INSTDIR\runtime\postgres\bin\pg_ctl.exe" 0 +3
    IfFileExists "$LOCALAPPDATA\Monika\data\pgdata\postmaster.pid" 0 +2
      nsExec::ExecToLog '"$INSTDIR\runtime\postgres\bin\pg_ctl.exe" stop -D "$LOCALAPPDATA\Monika\data\pgdata" -m fast -t 8'
  nsExec::ExecToLog 'taskkill /IM Monika.exe /T'
  nsExec::ExecToLog 'taskkill /IM monika-native.exe /T'
  Sleep 800
  nsExec::ExecToLog 'taskkill /F /IM Monika.exe /T'
  nsExec::ExecToLog 'taskkill /F /IM monika-native.exe /T'
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -Command "& { param([string]$$d) if ($$d) { $$p = [IO.Path]::GetFullPath($$d).TrimEnd([char]92) + [char]92; Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith($$p, [StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue } } }" "$INSTDIR"'
  Sleep 300
!macroend

!macro NSIS_HOOK_PREINSTALL
  ${If} $MonikaTierExplicit == ""
    Call MonikaApplyCmdlineArgs
  ${EndIf}
  !insertmacro MonikaStopActiveProcesses
!macroend

!macro NSIS_HOOK_POSTINSTALL
  CreateDirectory "$LOCALAPPDATA\Monika"

  ${IfNot} ${FileExists} "$INSTDIR\runtime\python\python.exe"
    ; Remote-Only NSIS installer bundles no local Python/Postgres runtime.
    StrCpy $MonikaModeValue "remote_only"
    StrCpy $MonikaModeExplicit "1"
  ${EndIf}

  ${If} $MonikaTierExplicit == "1"
  ${OrIfNot} ${FileExists} "$LOCALAPPDATA\Monika\.monika_tier"
    Push "$LOCALAPPDATA\Monika\.monika_tier"
    Push "$MonikaTierValue"
    Call MonikaWriteMarkerFile
  ${EndIf}

  ${If} $MonikaModeExplicit == "1"
  ${OrIfNot} ${FileExists} "$LOCALAPPDATA\Monika\.monika_mode"
    Push "$LOCALAPPDATA\Monika\.monika_mode"
    Push "$MonikaModeValue"
    Call MonikaWriteMarkerFile
  ${EndIf}

  IfFileExists "$SYSDIR\vcruntime140_1.dll" monika_vcredist_ok 0
    IfFileExists "$INSTDIR\runtime\VC_redist.x64.exe" 0 monika_vcredist_ok
      DetailPrint "Installing Microsoft Visual C++ x64 Runtime..."
      ExecWait '"$INSTDIR\runtime\VC_redist.x64.exe" /install /quiet /norestart' $0
  monika_vcredist_ok:
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  ${If} ${Silent}
    StrCpy $UninstDeleteData "0"
  ${EndIf}
  !insertmacro MonikaStopActiveProcesses
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ${IfNot} ${Silent}
    ${If} $UninstDeleteData == "1"
      DetailPrint "Removing user data in $LOCALAPPDATA\Monika as explicitly requested..."
      RMDir /r "$LOCALAPPDATA\Monika"
    ${EndIf}
  ${EndIf}
!macroend
