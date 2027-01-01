# Windows hosts: the TAP-Windows driver

tfam's Windows part is experimental. The versions below were read from the publishers' pages in November 2026.

## Why it is needed

tinc 1.1 on Windows talks to the network only through a **TAP-Windows** virtual adapter
(`src/windows/device.c` opens the adapter named by `Interface =`). It does not support Wintun.
tfam's Windows deploy (EXPERIMENTAL) writes `Interface = tf-<net>` and **stops** when no
TAP-Windows adapter of that name exists:

```
[win] ! no TAP-Windows adapter named tf-fam (missing): tinc on Windows needs one; installing
        TAP-Windows needs your go; deploy would stop here
```

Another program's tunnel adapter (Wintun, say) is not for tinc: leave it alone.

## The options

| | A: newest driver (tap-windows6 9.27.0) | B: last standalone installer (9.24.7) |
|---|---|---|
| Released | 2024-03-19 | 2022-09-07 |
| Source | https://github.com/OpenVPN/tap-windows6/releases/tag/9.27.0 | https://build.openvpn.net/downloads/releases/tap-windows-9.24.7-I601-Win10.exe |
| What you get | `dist.win10.zip` (185 KB): driver files only. Also `.msm` merge modules (not standalone installers) | NSIS installer: driver, `tapinstall.exe`, an uninstaller |
| Checksum / signature on the page | none published next to the assets | `.asc` signature beside the file |
| Creates the adapter | needs a separate tool (OpenVPN's `tapctl.exe`, or `devcon` from the WDK) | `tapinstall.exe`, included |
| Uninstall | remove the adapter, then `pnputil /delete-driver` | `Uninstall.exe /S` |
| Effort | more steps, newest fixes (9.27.0: an integer-overflow fix in packet sending) | fewest steps, older driver |

**Recommendation:** B for a first try (it has its own uninstaller, so it is the easiest to undo).
Move to A if 9.24.7 does not load on this Windows build.

**Check either way:** before relying on the driver, check that Windows accepts its signature (Device Manager shows the adapter without a
warning, and `Get-AuthenticodeSignature` on the `.cat` file reports `Valid`).

## Exact commands (run as Administrator on the Windows host)

### Option B

```powershell
# 1. Download and check (verify the .asc with OpenVPN's release key, or at least record the hash)
Invoke-WebRequest https://build.openvpn.net/downloads/releases/tap-windows-9.24.7-I601-Win10.exe -OutFile tap-windows-9.24.7-I601-Win10.exe
Get-FileHash -Algorithm SHA256 .\tap-windows-9.24.7-I601-Win10.exe
# 2. Install silently -> C:\Program Files\TAP-Windows
.\tap-windows-9.24.7-I601-Win10.exe /S
# 3. One adapter, then give it tfam's name
& "C:\Program Files\TAP-Windows\bin\tapinstall.exe" install "C:\Program Files\TAP-Windows\driver\OemVista.inf" tap0901
Get-NetAdapter | Where-Object InterfaceDescription -like 'TAP-Windows*'     # find the new one's name
netsh interface set interface name="<that name>" newname="tf-fam"
```

Undo: `& "C:\Program Files\TAP-Windows\Uninstall.exe" /S` (removes the driver and its adapters).

### Option A

```powershell
Invoke-WebRequest https://github.com/OpenVPN/tap-windows6/releases/download/9.27.0/dist.win10.zip -OutFile dist.win10.zip
Get-FileHash -Algorithm SHA256 .\dist.win10.zip
Expand-Archive .\dist.win10.zip -DestinationPath .\tap-9.27.0
# The zip's layout is not checked yet: expect an amd64 folder with OemVista.inf, tap0901.sys, tap0901.cat
Get-AuthenticodeSignature .\tap-9.27.0\amd64\tap0901.cat
pnputil /add-driver .\tap-9.27.0\amd64\OemVista.inf /install
# Create the adapter (needs tapctl.exe from an OpenVPN 2.5+ install, or devcon):
tapctl.exe create --hwid root\tap0901 --name tf-fam
```

Undo: `tapctl.exe delete tf-fam` (or remove the adapter in Device Manager), then
`pnputil /enum-drivers` to find the `oemNN.inf` of tap0901 and `pnputil /delete-driver oemNN.inf /uninstall`.

## After the adapter exists

`mesh-controller plan <name>.family --host <win>` should no longer print the TAP line.
A deploy stays behind `--experimental`.
