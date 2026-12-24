# Windows offline kit

Choose x64 or ARM64 to match the computer. Extract the complete ZIP before use. The kit contains its own Python and installed packages. The computer needs no separate Python setup.

- Run the architecture-matching Setup EXE to install for the current Windows user with Start menu and desktop shortcuts.
- Run `Install Studio.cmd "C:\Studio"` to install the extracted kit without the wizard. `Start Installed.cmd` starts the active version.
- Run `Start Portable.cmd` to work from the extracted kit. Its default data folder is `Data` next to the launcher. Use `--data-dir "D:\Lab data"` if the drive is read-only or you want the data on another volume.
- `offline-components.json` lists the bundled Python packages and the external instrument components. NI-VISA and the S-100 CCD SDK must be supplied separately for the corresponding physical instruments. Demo mode works with the included components.

An update is installed as a separate version. The installation log is `install-log.jsonl`. Check the local kit or select the previous version from the Release menu. Restart Studio after changing the active version.
