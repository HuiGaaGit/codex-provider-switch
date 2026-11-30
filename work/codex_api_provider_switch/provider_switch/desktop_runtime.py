from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True, slots=True)
class DesktopRuntime:
    command: Path
    codex_home: Path | None
    source: str


def _running_app_home(pid: int) -> Path | None:
    """Read only CODEX_HOME from the desktop process, never return its secrets.

    A failed read is different from an absent override: guessing the default
    after access denied could probe an unrelated CLI's credential store.
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    native = ctypes.WinDLL("ntdll")
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel.ReadProcessMemory.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    native.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p,
        wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
    ]
    native.NtQueryInformationProcess.restype = wintypes.LONG
    handle = kernel.OpenProcess(0x0400 | 0x0010, False, pid)
    if not handle:
        return None

    def read(address: int, size: int) -> bytes:
        data = ctypes.create_string_buffer(size)
        count = ctypes.c_size_t()
        if not kernel.ReadProcessMemory(handle, address, data, size, ctypes.byref(count)):
            raise OSError("Desktop environment unavailable")
        if count.value != size:
            raise OSError("Incomplete desktop environment")
        return data.raw

    try:
        info = (ctypes.c_void_p * 6)()
        if native.NtQueryInformationProcess(handle, 0, info, ctypes.sizeof(info), None) != 0:
            return None
        params = int.from_bytes(read(int(info[1]) + 0x20, 8), "little")
        address = int.from_bytes(read(params + 0x80, 8), "little")
        content = ""
        for _ in range(128):  # bound to 512 KiB; respect readable page boundaries
            size = 4096 - address % 4096
            content += read(address, size).decode("utf-16-le", errors="replace")
            address += size
            if "\0\0" in content:
                for entry in content.split("\0\0", 1)[0].split("\0"):
                    key, separator, value = entry.partition("=")
                    if separator and key.casefold() == "codex_home" and value.strip():
                        home = Path(value).expanduser()
                        # Do not resolve another process's relative path against our cwd.
                        return home.resolve() if home.is_absolute() else None
                return Path.home() / ".codex"
        return None
    except (OSError, ValueError, TypeError):
        return None
    finally:
        kernel.CloseHandle(handle)


def locate_desktop_runtime(
    *, runner: Callable = subprocess.run,
    home_reader: Callable[[int], Path | None] = _running_app_home,
) -> DesktopRuntime | None:
    """Locate App resources only. PATH, npm shims and CLI overrides are excluded."""
    if os.name != "nt":
        return None
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$items = @(Get-CimInstance Win32_Process -Filter "Name = 'ChatGPT.exe' OR Name = 'Codex.exe'")
$apps = @($items | Where-Object {
    $_.ExecutablePath -and
    (Test-Path -LiteralPath (Join-Path (Split-Path $_.ExecutablePath) 'resources\app.asar')) -and
    (Test-Path -LiteralPath (Join-Path (Split-Path $_.ExecutablePath) 'resources\codex.exe'))
})
$roots = @($apps | Where-Object { $_.ParentProcessId -notin $apps.ProcessId })
if ($roots.Count) {
    @($roots | ForEach-Object {
        @{root=(Split-Path $_.ExecutablePath); pid=$_.ProcessId}
    }) | ConvertTo-Json -Compress
} else {
    $installed = @((Get-AppxPackage -Name OpenAI.Codex -ErrorAction SilentlyContinue) | ForEach-Object {
        @{root=(Join-Path $_.InstallLocation 'app'); pid=0}
    })
    if (-not $installed.Count) {
        $locations = @(
            "$env:LOCALAPPDATA\Programs\Codex", "$env:LOCALAPPDATA\Codex",
            "$env:ProgramFiles\Codex"
        )
        $installed = @($locations | Where-Object {
            ((Test-Path -LiteralPath (Join-Path $_ 'ChatGPT.exe')) -or
             (Test-Path -LiteralPath (Join-Path $_ 'Codex.exe'))) -and
            (Test-Path -LiteralPath (Join-Path $_ 'resources\app.asar')) -and
            (Test-Path -LiteralPath (Join-Path $_ 'resources\codex.exe'))
        } | ForEach-Object { @{root=$_; pid=0} })
    }
    $installed | ConvertTo-Json -Compress
}
"""
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = runner(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=12, creationflags=subprocess.CREATE_NO_WINDOW, check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        data = json.loads(result.stdout)
        items = data if isinstance(data, list) else [data]
        runtimes = []
        for item in items:
            root = Path(item["root"])
            command = root / "resources/codex.exe"
            if not command.is_file() or not (root / "resources/app.asar").is_file():
                continue
            pid = int(item["pid"])
            home = home_reader(pid) if pid else Path.home() / ".codex"
            runtimes.append(DesktopRuntime(command, home, "running_app" if pid else "installed_app"))
        # Multiple independently configured Apps are ambiguous. Never pick a
        # CLI/default identity merely because it happens to be first.
        if len(runtimes) == 1:
            return runtimes[0]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        pass
    return None
