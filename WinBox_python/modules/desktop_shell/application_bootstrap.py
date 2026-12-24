"""WinBox 应用进程启动编排。

主要作用：集中创建 QApplication、迁移便携配置、处理单实例和启动 ResidentRuntime。
本模块不导入 MainWindow；调用方传入窗口工厂，避免后台常驻模式在启动时加载完整界面。
"""

import platform
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from modules.config_manager import BASE_DIR
from modules.config_services.config_portability_migration import migrate_portable_config_paths
from modules.common_widgets.path_drop import install_path_drop_support
from modules.common_widgets.input_appearance import install_input_appearance
from modules.desktop_shell.resident_runtime import ResidentRuntime
from modules.desktop_shell.single_instance import SingleInstanceController
from modules.interaction_guards import install_interaction_guards


SMOKE_TEST_ARG = "--smoke-test"
SMOKE_TEST_SETTINGS_ARG = "--smoke-test-settings"
UPDATE_HELPER_PID_ARG = "--winbox-update-helper-pid"
UPDATE_HELPER_PATH_ARG = "--winbox-update-helper-path"
UPDATE_LAUNCHER_PID_ARG = "--winbox-update-launcher-pid"


def _wait_for_update_helper(argv):
    """安装器交接时等待旧更新器退出，避免启动清理抢先碰到被占用的 EXE。"""
    if not getattr(sys, "frozen", False) or UPDATE_HELPER_PID_ARG not in argv:
        return
    try:
        pid_index = argv.index(UPDATE_HELPER_PID_ARG) + 1
        path_index = argv.index(UPDATE_HELPER_PATH_ARG) + 1
        pid = int(argv[pid_index])
        helper = __import__("pathlib").Path(argv[path_index]).resolve()
        launcher_pid = None
        if UPDATE_LAUNCHER_PID_ARG in argv:
            launcher_pid = int(argv[argv.index(UPDATE_LAUNCHER_PID_ARG) + 1])
            if launcher_pid <= 0:
                raise ValueError
    except (ValueError, IndexError, TypeError):
        raise ValueError("Invalid update helper handoff")
    expected_root = (BASE_DIR / ".winbox-update").resolve()
    if (helper.name != "WinBoxUpdateWorker.exe" or helper.parent.parent != expected_root
            or not helper.is_file()):
        raise ValueError("Invalid update helper identity")
    from modules.platform_services.app_update_install import wait_for_parent
    wait_for_parent(pid, helper)
    if launcher_pid is not None:
        launcher = helper.parent / "WinBoxUpdater.exe"
        if not launcher.is_file():
            raise ValueError("Invalid update launcher identity")
        wait_for_parent(launcher_pid, launcher)


def _close_firewall_authorization():
    """真正退出时断开已创建的防火墙会话，不为退出额外导入未使用的服务。"""
    service = sys.modules.get("modules.platform_services.firewall_session")
    if service is not None:
        service.close_firewall_session()


def app_icon_path():
    """返回运行时窗口和任务栏图标路径。

    返回值：存在的 icon.ico 路径；未找到时返回源码根目录候选路径。
    副作用：无。打包版图标位于 _internal，源码版位于 resources 或项目根目录。
    """

    candidates = [
        BASE_DIR / "resources" / "icon.ico",
        BASE_DIR / "_internal" / "icon.ico",
        BASE_DIR / "icon.ico",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return candidates[-1]


def set_windows_app_id():
    """设置 Windows 任务栏 AppUserModelID。

    返回值：无。副作用：仅在 Windows 调用系统 shell API，使任务栏使用 WinBox 图标。
    非 Windows 或系统 API 不可用时静默跳过，不影响应用启动。
    """

    if platform.system().lower() != "windows":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WinBox.WinBox.0.0.1")
    except Exception:
        pass


def run_desktop_application(main_window_factory, argv=None, background=False, app_version=None):
    """启动完整或后台 WinBox 运行时。

    参数：main_window_factory 接收 ResidentRuntime 并返回 MainWindow；argv 是可选命令行；
    background 为 True 时不立即显示窗口。返回值是 QApplication 事件循环退出码。
    副作用：迁移随包资源路径、创建单实例服务、托盘和常驻运行时；不在这里导入页面模块。
    调用限制：每个进程只能调用一次。冒烟参数只构造窗口验证资源，不创建运行时或单实例服务。
    """

    from modules.error_log_hooks import install_error_logging
    error_hooks = install_error_logging()
    if error_hooks is not None:
        error_hooks.install_qt()

    argv = list(sys.argv if argv is None else argv)
    _wait_for_update_helper(argv)
    if getattr(sys, "frozen", False) and SMOKE_TEST_ARG not in argv:
        from modules.platform_services.app_update_install import recover_interrupted_update
        if recover_interrupted_update(BASE_DIR):
            return 0
    set_windows_app_id()
    app = QApplication(argv)
    install_interaction_guards(app)
    install_path_drop_support(app)
    install_input_appearance(app)
    app.setWindowIcon(QIcon(str(app_icon_path())))

    if SMOKE_TEST_ARG in argv:
        return _run_smoke_test(app, main_window_factory, argv)

    # Repair portable paths before constructing the normal UI, without changing smoke-test inputs.
    migrate_portable_config_paths()
    runtime = None

    def activate_existing_window():
        """把第二次启动请求延迟到运行时已完成创建后处理。"""

        if runtime is None:
            QTimer.singleShot(0, activate_existing_window)
            return
        runtime.show_main_window()

    single_instance = SingleInstanceController(activate_existing_window, app)
    if not single_instance.acquire():
        return 0
    from modules.app_update_services.official_config_install import apply_completed_update
    while True:
        try:
            config_merged = apply_completed_update(BASE_DIR)
            break
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception("Official configuration merge failed")
            from modules.common_widgets.common_dialogs import ConfirmDialog
            message = ("\u66f4\u65b0\u5df2\u5b89\u88c5\uff0c\u4f46\u914d\u7f6e\u5408\u5e76\u5931\u8d25\uff0c\u65e7\u914d\u7f6e\u4f1a\u5c3d\u529b\u4fdd\u7559\u6216\u6062\u590d\u3002\n"
                       "\u539f\u56e0\uff1a" + str(exc) + "\n\u8bf7\u68c0\u67e5\u914d\u7f6e\u6587\u4ef6\u548c\u5199\u5165\u6743\u9650\uff0c\u7136\u540e\u91cd\u8bd5\u3002")
            dialog = ConfirmDialog("\u914d\u7f6e\u5408\u5e76\u5931\u8d25", message,
                                   yes_text="\u91cd\u8bd5", no_text="\u9000\u51fa")
            if not dialog.exec():
                single_instance.close()
                return 1
    if config_merged:
        migrate_portable_config_paths()
    app.aboutToQuit.connect(single_instance.close)
    app.aboutToQuit.connect(_close_firewall_authorization)

    def create_main_window():
        """由 ResidentRuntime 按需调用窗口工厂，避免后台模式预加载主窗口。"""

        return main_window_factory(runtime)

    runtime = ResidentRuntime(create_main_window, app)
    if app_version is not None:
        from modules.desktop_shell.app_update_presenter import AppUpdatePresenter
        runtime.app_updates = AppUpdatePresenter(app_version, runtime)
        app.winbox_app_updates = runtime.app_updates
        runtime.app_updates.activityChanged.connect(runtime.notify_activity_changed)
        runtime.app_updates.activityChanged.connect(lambda: runtime._finish_exit() if runtime._exiting and getattr(runtime, "_app_update_exit_waiting", False) else None)
        app.aboutToQuit.connect(runtime.app_updates.stop)
        runtime._startup_firewall_controller.finished.connect(
            lambda success, error: runtime.app_updates.window_ready(firewall_ready=success))
    runtime.start(background=background)
    return app.exec()


def _run_smoke_test(app, main_window_factory, argv):
    """执行发布包冷启动检查，不启动托盘、常驻功能或下载引擎。

    参数：app 是已创建的 QApplication；main_window_factory 创建无运行时测试窗口；argv
    决定是否覆盖设置页延迟导入。返回值为 0 或 1。
    副作用：创建并立即释放主窗口及可选设置页，不写入用户配置。
    """

    smoke_window = main_window_factory(None)
    if SMOKE_TEST_SETTINGS_ARG in argv:
        smoke_window.setupSettingsPage()
    app.processEvents()
    valid = smoke_window.ui is not None and not smoke_window.windowIcon().isNull()
    smoke_window.close()
    return 0 if valid else 1
