Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Morichill.RFEAnalyticsStudio"
Name "RFE Analytics Studio ${VER} (${ARCH})"
OutFile "${OUTPUT}"
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\RFE Analytics Studio"
InstallDirRegKey HKCU "${KEY}" "InstallLocation"
SetCompressor /SOLID zlib
VIProductVersion "${VER}.0"
VIAddVersionKey "ProductName" "RFE Analytics Studio"
VIAddVersionKey "FileDescription" "RFE Analytics Studio Setup"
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
LangString Occupied ${LANG_RUSSIAN} "Выберите новую или пустую папку. Для обновления сначала удалите приложение через Параметры Windows."
LangString Occupied ${LANG_ENGLISH} "Choose a new or empty directory. To upgrade, uninstall the application from Windows Settings first."

Function .onInit
  SetShellVarContext current
  System::Alloc 64
  Pop $0
  System::Call 'kernel32::GetNativeSystemInfo(p r0)'
  System::Call '*$0(&i2 .r1)'
  System::Free $0
  ${If} $1 != ${CPU}
    MessageBox MB_ICONSTOP "$(WrongArch)" /SD IDOK
    SetErrorLevel 2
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
    Goto blocked
  ${EndIf}
  IfFileExists "$INSTDIR\*.*" blocked install
blocked:
  MessageBox MB_ICONSTOP "$(Occupied)" /SD IDOK
  SetErrorLevel 2
  Abort
install:
  SetOutPath "$INSTDIR\app"
  File /r "${BUNDLE}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "DisplayName" "RFE Analytics Studio"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VER}"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\app\studio\assets\rook.ico"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  CreateShortcut "$SMPROGRAMS\RFE Analytics Studio.lnk" "$INSTDIR\app\runtime\pythonw.exe" '"$INSTDIR\app\Run Studio.pyw"' "$INSTDIR\app\studio\assets\rook.ico"
SectionEnd

Section "$(DesktopShortcut)"
  CreateShortcut "$DESKTOP\RFE Analytics Studio.lnk" "$INSTDIR\app\runtime\pythonw.exe" '"$INSTDIR\app\Run Studio.pyw"' "$INSTDIR\app\studio\assets\rook.ico"
SectionEnd

Section "Uninstall"
  ReadRegStr $0 HKCU "${KEY}" "InstallLocation"
  StrCmp $0 "$INSTDIR" 0 done
  Delete "$SMPROGRAMS\RFE Analytics Studio.lnk"
  Delete "$DESKTOP\RFE Analytics Studio.lnk"
  RMDir /r "$INSTDIR\app"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${KEY}"
done:
SectionEnd
