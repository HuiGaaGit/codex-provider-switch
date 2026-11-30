from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from provider_switch.auth_manager import CodexAuthError, CodexAuthManager
from provider_switch.config_manager import discover_codex_homes
from provider_switch.desktop_runtime import DesktopRuntime, _running_app_home, locate_desktop_runtime
from tests.test_auth_and_deployment import build_controller


class DesktopAuthIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app_home = self.root / "app-home"
        self.cli_home = self.root / "cli-home"
        self.app_home.mkdir()
        self.cli_home.mkdir()
        self.cli_auth = self.cli_home / "auth.json"
        self.cli_auth.write_text('{"auth_mode":"chatgpt","test":"cli-only"}', encoding="utf-8")
        self.runtime = DesktopRuntime(self.root / "App/resources/codex.exe", self.app_home, "running_app")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def manager(self, output: str, code: int = 0, **kwargs) -> CodexAuthManager:
        self.runner = Mock(return_value=subprocess.CompletedProcess([], code, output, ""))
        return CodexAuthManager(
            self.app_home, runner=self.runner, runtime_locator=lambda: self.runtime, **kwargs
        )

    def test_cli_login_and_environment_cannot_unlock_signed_out_app(self) -> None:
        before = self.cli_auth.read_bytes()
        variables = {
            "CODEX_HOME": str(self.cli_home), "CODEX_CLI_PATH": "external-codex.exe",
            "OPENAI_API_KEY": "test-cli-key", "CODEX_API_KEY": "test-cli-key",
            "CODEX_ACCESS_TOKEN": "test-cli-token", "CODEX_AUTH_JSON": str(self.cli_auth),
            "OPENAI_BASE_URL": "https://cli.example/v1", "CHATGPT_BASE_URL": "https://cli.example",
            "CODEX_APP_SERVER_LOGIN_CLIENT_ID": "external-cli-client", "HTTPS_PROXY": "http://proxy.example",
        }
        with patch.dict(os.environ, variables):
            status = self.manager("Not logged in", 1).status()
        self.assertEqual("signed_out", status.state)
        self.assertFalse(status.official_account_logged_in)
        argv = self.runner.call_args.args[0]
        options = self.runner.call_args.kwargs
        self.assertEqual([str(self.runtime.command), "login", "status"], argv)
        self.assertEqual(str(self.app_home), options["env"]["CODEX_HOME"])
        self.assertEqual(str(self.app_home), options["cwd"])
        for key in variables.keys() - {"CODEX_HOME", "HTTPS_PROXY"}:
            self.assertNotIn(key, options["env"])
        self.assertEqual("http://proxy.example", options["env"]["HTTPS_PROXY"])
        self.assertEqual(before, self.cli_auth.read_bytes())

    def test_app_account_is_detected_even_when_no_auth_file_keyring(self) -> None:
        status = self.manager("Logged in using ChatGPT").status()
        self.assertTrue(status.official_account_logged_in)
        self.assertFalse(status.auth_file_exists)
        self.assertEqual(self.runtime.command, status.runtime_path)

    def test_api_key_line_with_chatgpt_warning_is_not_official_login(self) -> None:
        status = self.manager("Warning: ChatGPT not selected\nLogged in using an API key - test-value").status()
        self.assertEqual("api_key", status.state)
        self.assertFalse(status.official_account_logged_in)
        self.assertNotIn("test-value", status.label + status.detail)

    def test_failed_app_config_check_is_unknown_not_signed_out(self) -> None:
        status = self.manager("Configuration invalid", 1).status()
        self.assertEqual("unknown", status.state)

    def test_missing_app_never_falls_back_to_cli_or_deletes_credentials(self) -> None:
        self.runtime = None
        manager = self.manager("Logged in using ChatGPT")
        auth = self.app_home / "auth.json"
        auth.write_text('{"test":"app-only"}', encoding="utf-8")
        status = manager.status()
        self.assertEqual("unavailable", status.state)
        self.assertFalse(status.official_account_logged_in)
        with self.assertRaises(CodexAuthError):
            manager.logout()
        self.runner.assert_not_called()
        self.assertTrue(auth.exists())

    def test_unreadable_app_directory_never_guesses_cli_home(self) -> None:
        self.runtime = DesktopRuntime(self.runtime.command, None, "running_app")
        status = self.manager("Logged in using ChatGPT").status()
        self.assertEqual("unknown", status.state)
        self.runner.assert_not_called()

    def test_home_mismatch_blocks_all_auth_actions_without_mutation(self) -> None:
        self.runtime = DesktopRuntime(self.runtime.command, self.cli_home, "running_app")
        popen = Mock()
        manager = self.manager("Logged in using ChatGPT", popen_factory=popen)
        self.assertEqual("home_mismatch", manager.status().state)
        before = self.cli_auth.read_bytes()
        for action in (manager.login_interactive, manager.logout):
            with self.assertRaises(CodexAuthError):
                action()
        self.runner.assert_not_called()
        popen.assert_not_called()
        self.assertEqual(before, self.cli_auth.read_bytes())

    def test_login_and_logout_use_same_app_context_leave_other_cli_untouched(self) -> None:
        process = Mock()
        process.wait.return_value = 0
        popen = Mock(return_value=process)
        manager = self.manager("Logged in using ChatGPT", popen_factory=popen)
        before = self.cli_auth.read_bytes()
        self.assertTrue(manager.login_interactive().official_account_logged_in)
        self.assertEqual(
            [str(self.runtime.command), "-c", 'forced_login_method="chatgpt"', "login"],
            popen.call_args.args[0],
        )
        self.assertEqual(str(self.app_home), popen.call_args.kwargs["cwd"])
        self.runner.side_effect = (
            subprocess.CompletedProcess([], 0, "Logged out", ""),
            subprocess.CompletedProcess([], 1, "Not logged in", ""),
        )
        self.assertEqual("signed_out", manager.logout().state)
        self.assertEqual([str(self.runtime.command), "logout"], self.runner.call_args_list[-2].args[0])
        self.assertEqual(before, self.cli_auth.read_bytes())

    def test_failed_logout_does_not_remove_app_auth_file(self) -> None:
        auth = self.app_home / "auth.json"
        auth.write_text('{"test":"app-only"}', encoding="utf-8")
        manager = self.manager("", 1)
        with self.assertRaises(CodexAuthError):
            manager.logout()
        self.assertTrue(auth.exists())

    def test_home_mismatch_cannot_switch_official_or_modify_api_on_clear(self) -> None:
        controller = build_controller(self.root, active_glm=True)
        controller.settings.retain_official_auth = True
        controller.auth = CodexAuthManager(
            controller.codex_home, runner=Mock(), runtime_locator=lambda: self.runtime,
        )
        before = controller.config.config_path.read_bytes()
        credentials = dict(controller.credentials)
        for action in (
            lambda: controller.switch_profile("openai"),
            controller.clear_official_login,
            lambda: controller.deploy_profile("glm", False),
            controller.login_and_switch_official,
        ):
            with self.subTest(action=action), self.assertRaises(CodexAuthError):
                action()
            self.assertEqual(before, controller.config.config_path.read_bytes())
            self.assertEqual(credentials, controller.credentials)
            self.assertTrue(controller.settings.retain_official_auth)

    def test_cached_login_from_another_home_does_not_unlock_official(self) -> None:
        from provider_switch.auth_manager import AuthStatus
        controller = build_controller(self.root)
        controller.settings.retain_official_auth = True
        self.assertFalse(controller.openai_available(AuthStatus("chatgpt", True, self.cli_auth)))


@unittest.skipUnless(os.name == "nt", "Windows desktop runtime")
class DesktopRuntimeLocatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "resources").mkdir()
        (self.root / "resources/codex.exe").touch()
        (self.root / "resources/app.asar").touch()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def runner(self, records) -> Mock:
        return Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(records), ""))

    def test_running_app_root_and_home_are_authoritative(self) -> None:
        home = self.root / "AppHome"
        reader = Mock(return_value=home)
        result = locate_desktop_runtime(
            runner=self.runner([{"root": str(self.root), "pid": 123}]), home_reader=reader,
        )
        self.assertEqual(self.root / "resources/codex.exe", result.command)
        self.assertEqual(home, result.codex_home)
        reader.assert_called_once_with(123)

    def test_standalone_cli_root_is_rejected(self) -> None:
        cli_root = self.root / "npm"
        cli_root.mkdir()
        (cli_root / "codex.exe").touch()
        result = locate_desktop_runtime(runner=self.runner([{"root": str(cli_root), "pid": 12}]))
        self.assertIsNone(result)

    def test_installed_app_default_ignores_shell_codex_home(self) -> None:
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "CLIHome")}):
            result = locate_desktop_runtime(runner=self.runner({"root": str(self.root), "pid": 0}))
        self.assertEqual(Path.home() / ".codex", result.codex_home)
        self.assertEqual("installed_app", result.source)

    def test_ambiguous_apps_and_failed_discovery_do_not_choose_cli(self) -> None:
        records = [{"root": str(self.root), "pid": value} for value in (12, 13)]
        result = locate_desktop_runtime(runner=self.runner(records), home_reader=lambda pid: self.root)
        self.assertIsNone(result)
        failed = Mock(side_effect=subprocess.TimeoutExpired("test", 12))
        self.assertIsNone(locate_desktop_runtime(runner=failed))

    def test_directory_discovery_prefers_app_even_before_first_config(self) -> None:
        app_home = self.root / "AppHome"
        cli_home = self.root / "CLIHome"
        runtime = DesktopRuntime(self.root / "resources/codex.exe", app_home, "running_app")
        with patch.dict(os.environ, {"CODEX_HOME": str(cli_home)}), patch(
            "provider_switch.config_manager.locate_desktop_runtime", return_value=runtime,
        ):
            homes = discover_codex_homes()
        self.assertEqual(app_home, homes[0])
        self.assertNotIn(cli_home, homes)

    def test_native_home_reader_extracts_only_child_desktop_home(self) -> None:
        import sys
        home = self.root / "模拟 App 目录"
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(15)"],
            env={**os.environ, "CODEX_HOME": str(home), "TEST_CLI_TOKEN": "test-not-returned"},
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            self.assertEqual(home, _running_app_home(child.pid))
        finally:
            child.terminate()
            child.wait(timeout=5)
