from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .desktop_runtime import DesktopRuntime, locate_desktop_runtime


class CodexAuthError(RuntimeError):
    pass


class _AppBindingError(CodexAuthError):
    def __init__(self, state: str, message: str) -> None:
        super().__init__(message)
        self.state = state


@dataclass(slots=True)
class AuthStatus:
    state: str
    auth_file_exists: bool
    auth_path: Path
    detail: str = ""
    runtime_path: Path | None = None

    @property
    def logged_in(self) -> bool:
        return self.state in {"chatgpt", "api_key", "authenticated"}

    @property
    def official_account_logged_in(self) -> bool:
        """Only ChatGPT/account credentials unlock the OpenAI direct profile."""
        # An auth file or an unclassified "authenticated" response can also
        # represent an API key/workload credential. Only the explicit ChatGPT
        # account state is allowed to re-enable the official direct route.
        return self.state == "chatgpt"
    @property
    def label(self) -> str:
        return {
            "chatgpt": "Codex App：已保存 ChatGPT 官方账号凭据",
            "api_key": "Codex App：检测到 API Key（非官方账号登录态）",
            "authenticated": "检测到未分类凭据（不启用官方直连）",
            "signed_out": "Codex App：未登录 OpenAI",
            "unavailable": "未找到 Codex App 认证程序",
            "home_mismatch": "所选配置目录与 Codex App 不一致",
            "unknown": "Codex App 登录状态无法确认",
        }.get(self.state, "登录状态无法确认")


Runner = Callable[..., Any]
PopenFactory = Callable[..., Any]


def _hidden_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _login_flags() -> int:
    return subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0


class CodexAuthManager:
    """Bind authentication to the desktop runtime and its credential directory.

    The App's bundled executable implements the supported login commands;
    a separately installed CLI and its environment must never decide status.
    """

    def __init__(
        self,
        codex_home: Path,
        *,
        runner: Runner = subprocess.run,
        popen_factory: PopenFactory = subprocess.Popen,
        command: str | None = None,
        runtime_locator: Callable[[], DesktopRuntime | None] | None = None,
    ) -> None:
        self.codex_home = codex_home.expanduser().resolve(strict=False)
        self.auth_path = self.codex_home / "auth.json"
        self._runner = runner
        self._popen = popen_factory
        # Explicit command is for isolated integrations/tests, never populated
        # from PATH, settings, CODEX_CLI_PATH or the current shell.
        self._explicit_runtime = (
            DesktopRuntime(Path(command), self.codex_home, "explicit") if command else None
        )
        self._runtime_locator = runtime_locator or locate_desktop_runtime
        self._runtime: DesktopRuntime | None = None
        self._runtime_checked_at = float("-inf")

    def _app_runtime(self) -> DesktopRuntime:
        if self._explicit_runtime is not None:
            return self._explicit_runtime
        if time.monotonic() - self._runtime_checked_at >= 5:
            self._runtime = self._runtime_locator()
            self._runtime_checked_at = time.monotonic()
        runtime = self._runtime
        if runtime is None:
            raise _AppBindingError("unavailable", "请安装或启动 Codex App；不会使用单独安装的 CLI 登录态。")
        if runtime.codex_home is None:
            raise _AppBindingError("unknown", "无法确认运行中 App 的配置目录，请检查 App 后重新检测。")
        if runtime.codex_home.resolve(strict=False) != self.codex_home:
            raise _AppBindingError(
                "home_mismatch", f"请将 Codex Home 设为 App 的目录：{runtime.codex_home}；未读取其他目录凭据。"
            )
        return runtime

    def _argv(self, *args: str) -> list[str]:
        """Build a subprocess argv that works for exe and Windows shims."""
        command = str(self._app_runtime().command)
        if os.name == "nt" and Path(command).suffix.casefold() in {".cmd", ".bat"}:
            return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", command, *args]
        return [command, *args]

    def _environment(self) -> dict[str, str]:
        env = os.environ.copy()
        excluded = {
            "OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL",
            "CHATGPT_BASE_URL", "CODEX_CLI_PATH", "CODEX_AUTH_TOKEN", "OPENAI_ORG_ID",
            "OPENAI_ORGANIZATION", "OPENAI_PROJECT_ID", "CODEX_AUTH_JSON",
            "CODEX_REFRESH_TOKEN_URL_OVERRIDE", "CODEX_REVOKE_TOKEN_URL_OVERRIDE",
        }
        for key in list(env):
            if key.upper() in excluded or key.upper().startswith("CODEX_APP_SERVER_LOGIN_"):
                del env[key]
        env["CODEX_HOME"] = str(self.codex_home)
        return env

    def _login_command(self) -> list[str]:
        """Native APIs may prefer API auth; explicit official login overrides it.

        The override applies to this process only, never to config.toml.
        """
        return self._argv("-c", 'forced_login_method="chatgpt"', "login")

    def status(self) -> AuthStatus:
        exists = self.auth_path.exists()
        try:
            runtime = self._app_runtime()
            result = self._runner(
                self._argv("login", "status"),
                capture_output=True,
                text=True,
                timeout=20,
                creationflags=_hidden_flags(),
                env=self._environment(),
                cwd=str(self.codex_home),
                check=False,
            )
        except _AppBindingError as exc:
            return AuthStatus(exc.state, exists, self.auth_path, str(exc))
        except (OSError, subprocess.SubprocessError):
            return AuthStatus("unknown", exists, self.auth_path, "App 认证检查失败，请重新检查。")
        output = f"{getattr(result, 'stdout', '')}\n{getattr(result, 'stderr', '')}".casefold()
        match = re.search(r"(?m)^logged in using ([^\r\n]+)", output)
        if getattr(result, "returncode", 1) == 0 and match:
            method = match.group(1).strip()
            if method.startswith("chatgpt"):
                state = "chatgpt"
            elif method.startswith(("an api key", "api key")):
                state = "api_key"
            else:
                state = "authenticated"
            return AuthStatus(state, exists, self.auth_path, runtime_path=runtime.command)
        if "not logged" in output or "login required" in output:
            return AuthStatus("signed_out", exists, self.auth_path, runtime_path=runtime.command)
        return AuthStatus("unknown", exists, self.auth_path, "App 认证检查未返回可确认的结果。", runtime.command)

    def logout(self) -> AuthStatus:
        try:
            result = self._runner(
                self._argv("logout"),
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=_hidden_flags(),
                env=self._environment(),
                cwd=str(self.codex_home),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise CodexAuthError("无法执行 App 退出登录，凭据文件未删除。") from exc
        if result is not None and getattr(result, "returncode", 1) != 0:
            output = f"{getattr(result, 'stdout', '')}\n{getattr(result, 'stderr', '')}".casefold()
            if "not logged" not in output:
                raise CodexAuthError("App 未能清除当前登录态，请在 Codex App 中退出后重新检查。")
        try:
            self.auth_path.unlink(missing_ok=True)
        except OSError as exc:
            raise CodexAuthError(f"无法删除 {self.auth_path.name}：{exc}") from exc
        status = self.status()
        if status.official_account_logged_in:
            raise CodexAuthError("凭据仍由系统凭据库或工作负载身份提供，未能完全退出。")
        return status

    def login_interactive(self) -> AuthStatus:
        try:
            process = self._popen(
                self._login_command(),
                env=self._environment(),
                cwd=str(self.codex_home),
                creationflags=_login_flags(),
            )
            return_code = process.wait()
        except (OSError, subprocess.SubprocessError) as exc:
            raise CodexAuthError(f"无法启动 Codex 登录：{exc}") from exc
        if return_code != 0:
            raise CodexAuthError("Codex 登录未完成，请重试并完成浏览器授权。")
        status = self.status()
        if not status.official_account_logged_in:
            raise CodexAuthError(
                "登录进程已结束，但未检测到 OpenAI 官方账号登录态；API Key 登录不能启用官方直连。"
            )
        return status
