# Shell icons

`icon-source.png` is the neutral ALIS mark, the source for the app icon. A deployment can replace it before building.

The platform icon set referenced by `tauri.conf.json` (`32x32.png`, `128x128.png`,
`128x128@2x.png`, `icon.icns`, `icon.ico`) is GENERATED on the build host, once, with:

    npm run tauri icon src-tauri/icons/icon-source.png

(That command produces all platform sizes incl. the Windows `.ico`.) The generated files
are committed by the build host or produced as part of `tauri build`. They are not checked
in from WSL because icon generation + native packaging happen on the Windows build host.
