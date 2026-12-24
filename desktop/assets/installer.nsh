; 安装程序会把自己复制一份留作增量更新用（两百多兆，卸载也不删）。现在没有自动更新，装完就删掉。
!macro customInstall
  ${if} $installMode == "all"
    SetShellVarContext current
  ${endif}
  Delete "$LOCALAPPDATA\${APP_INSTALLER_STORE_FILE}"
  RMDir "$LOCALAPPDATA\pinejay-desktop-updater"
  ${if} $installMode == "all"
    SetShellVarContext all
  ${endif}
!macroend
