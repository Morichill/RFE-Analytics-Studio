Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Morichill.RFEAnalyticsStudio"
Name "RFE Analytics Studio ${VER} (${ARCH})"
OutFile "${OUTPUT}"
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\RFE Analytics Studio"
InstallDirRegKey HKCU "${KEY}" "InstallLocation"
SetCompressor /SOLID zlib
ShowInstDetails show
VIProductVersion "${NUMVER}.0"
VIAddVersionKey "ProductName" "RFE Analytics Studio"
VIAddVersionKey "FileDescription" "RFE Analytics Studio Offline Setup"
VIAddVersionKey "FileVersion" "${VER}"
VIAddVersionKey "LegalCopyright" "RFE Analytics Studio contributors"
!define MUI_ICON "${BUNDLE}\studio\assets\rook.ico"
!define MUI_UNICON "${BUNDLE}\studio\assets\rook.ico"
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Russian"
!insertmacro MUI_LANGUAGE "English"
LangString DesktopShortcut ${LANG_RUSSIAN} "Ярлык на рабочем столе"
LangString DesktopShortcut ${LANG_ENGLISH} "Desktop shortcut"
LangString WrongArch ${LANG_RUSSIAN} "Для этого компьютера требуется установщик другой архитектуры."
LangString WrongArch ${LANG_ENGLISH} "Choose the installer matching this computer architecture."
LangString Occupied ${LANG_RUSSIAN} "Выберите папку действующей установки или новую папку."
LangString Occupied ${LANG_ENGLISH} "Choose the current installation folder or a new directory."
LangString UnpackFailed ${LANG_RUSSIAN} "Не удалось распаковать встроенный Python. Повторно скачайте полный установщик."
LangString UnpackFailed ${LANG_ENGLISH} "Unable to extract the embedded Python runtime. Download the complete installer again."
LangString InstallFailed ${LANG_RUSSIAN} "Установка прервана. Подробности находятся в install-log.jsonl в выбранной папке и в окне установщика."
LangString InstallFailed ${LANG_ENGLISH} "Installation stopped. See install-log.jsonl in the selected folder and the setup details."

Function .onInit
  SetShellVarContext current
  ${IfNot} ${IsNativeMachineArchitecture} ${CPU}
    MessageBox MB_ICONSTOP "$(WrongArch)" /SD IDOK
    SetErrorLevel 20
    Abort
  ${EndIf}
FunctionEnd

Function un.onInit
  SetShellVarContext current
FunctionEnd

Section "RFE Analytics Studio" Application
  SectionIn RO
  ReadRegStr $0 HKCU "${KEY}" "InstallLocation"
  ${If} $0 != ""
    ${If} $0 != $INSTDIR
      Goto blocked
    ${EndIf}
  ${Else}
    IfFileExists "$INSTDIR\active.json" install
    IfFileExists "$INSTDIR\install-log.jsonl" install
    IfFileExists "$INSTDIR\*.*" blocked install
  ${EndIf}
  Goto install
blocked:
  MessageBox MB_ICONSTOP "$(Occupied)" /SD IDOK
  SetErrorLevel 21
  Abort
install:
  InitPluginsDir
  SetOutPath "$PLUGINSDIR\bundle"
  ClearErrors
  File /r /x __pycache__ /x "*.pyc" "${BUNDLE}\*.*"
  IfErrors unpack_failed
  IfFileExists "$PLUGINSDIR\bundle\runtime\python.exe" +2
  Goto unpack_failed
  nsExec::ExecToLog '"$PLUGINSDIR\bundle\runtime\python.exe" -B -m studio.releases install "$PLUGINSDIR\bundle" "$INSTDIR"'
  Pop $0
  StrCmp $0 "0" installed
  MessageBox MB_ICONSTOP "$(InstallFailed)" /SD IDOK
  SetErrorLevel 23
  Abort
unpack_failed:
  MessageBox MB_ICONSTOP "$(UnpackFailed)" /SD IDOK
  SetErrorLevel 22
  Abort
installed:
  SetOutPath "$INSTDIR"
  SetOverwrite try
  File /oname=Studio.ico "${BUNDLE}\studio\assets\rook.ico"
  SetOverwrite on
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "DisplayName" "RFE Analytics Studio"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VER}"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\Studio.ico"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  nsExec::ExecToLog '"$PLUGINSDIR\bundle\runtime\python.exe" -B -m studio.windows_shortcut create "$INSTDIR" "$SMPROGRAMS\RFE Analytics Studio.lnk"'
  Pop $0
  StrCmp $0 "0" +3
  SetErrorLevel 24
  Abort
SectionEnd

Section "$(DesktopShortcut)"
  nsExec::ExecToLog '"$PLUGINSDIR\bundle\runtime\python.exe" -B -m studio.windows_shortcut create "$INSTDIR" "$DESKTOP\RFE Analytics Studio.lnk"'
  Pop $0
  StrCmp $0 "0" +3
  SetErrorLevel 24
  Abort
SectionEnd

Section "Uninstall"
  ReadRegStr $0 HKCU "${KEY}" "InstallLocation"
  StrCmp $0 "$INSTDIR" 0 done
  IfFileExists "$INSTDIR\active.json" 0 done
  Delete "$SMPROGRAMS\RFE Analytics Studio.lnk"
  Delete "$DESKTOP\RFE Analytics Studio.lnk"
  RMDir /r "$INSTDIR\versions"
  RMDir /r "$INSTDIR\launcher"
  Delete "$INSTDIR\Start Installed.cmd"
  Delete "$INSTDIR\Start Installed.pyw"
  Delete "$INSTDIR\Start Installed.ps1"
  Delete "$INSTDIR\active.json"
  Delete "$INSTDIR\Studio.ico"
  Delete "$INSTDIR\Uninstall.exe"
  DeleteRegKey HKCU "${KEY}"
done:
SectionEnd
