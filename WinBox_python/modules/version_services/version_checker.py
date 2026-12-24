# ///////////////////////////////////////////////////////////////
#
# BY: WANDERSON M.PIMENTA
# PROJECT MADE WITH: Qt Designer and PySide6
# V: 1.0.0
#
# This project can be used freely for all uses, as long as they maintain the
# respective credits only in the Python scripts, any information in the visual
# interface (GUI) can be modified without any implication.
#
# There are limitations on Qt licenses if you want to use your products
# commercially, I recommend reading them on the official website:
# https://doc.qt.io/qtforpython/licenses.html
#
# ///////////////////////////////////////////////////////////////

"""
版本检测引擎模块
=====================

职责范围：
  1. 执行用户自定义脚本（Python/BAT）获取软件最新版本和下载链接
  2. 从本地 EXE/文件提取当前安装版本
  3. 版本号比较（semver / 数字分段 / 日期格式）
  4. 通过 Qt 信号向 UI 报告检测结果

脚本输出约定：
  用户脚本必须向 stdout 输出 JSON 字典，格式如下：
  {
    "success": true/false,
    "name": "软件名称",
    "version": "最新版本号",
    "download_url": "下载链接",
    "filename": "建议文件名（可选）",
    "architecture": "x64/x86（可选）",
    "source": "来源描述（可选）",
    "notes": "备注（可选）"
  }
  退出码 0 表示成功，非 0 表示失败。

版本号比较规则：
  - 优先尝试 semver 解析（如 1.2.3）
  - 回退到数字分段比较（如 1.2.3.4）
  - 再回退到日期比较（如 2024.01.15）
  - 最后按字符串字典序比较
"""

import json
import subprocess
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal, QTimer

from modules.config_manager import ConfigManager
from modules.error_logs import record_message
from modules.platform_services.system_architecture import preferred_download_architecture
from .exe_arch import detect_exe_architecture
from .local_exe import (
    find_local_exe_path as _find_local_exe_path,
    version_check_exe_paths as _version_check_exe_paths,
)
from .local_version import LocalVersionExtractor
from .version_compare import is_newer_version
from .script_runner import ScriptRunner
from .download_size import has_missing_download_sizes
from scripts.python_script_host import build_python_script_command


# ======================================================================
class VersionChecker(QObject):
    """版本检测器主服务。

    整合脚本执行和本地版本提取，统一管理检查流程。

    信号：
      checkStarted(software_id: str)
       checkCompleted(software_id: str, result: dict)
       checkFailed(software_id: str, error: str)
       allChecksCompleted()
       activityChanged()                         - 单项或批量检测忙闲状态变化
    """

    checkStarted = Signal(str)
    checkCompleted = Signal(str, dict)
    checkFailed = Signal(str, str)
    checkNetworkProgress = Signal(str, str, str)  # software_id, message, level
    checkRetrying = Signal(str, str, int)  # software_id, name, 第几次重试
    allChecksCompleted = Signal()
    activityChanged = Signal()
    # 后台线程提取本地版本完成时发出，参数：software_id, current_version, node, standalone, arch。
    localVersionReady = Signal(str, object, object, bool, object)

    # 成功结果缓存：同一软件 1 小时内跳过重复检测，避免耗尽 GitHub API 额度。
    _check_cache = {}
    _CACHE_TTL = 3600
    # 版本脚本通常都要联网。限制批量检测并发，避免同时启动大量脚本挤满代理连接。
    _MAX_CONCURRENT_CHECKS = 3

    # 这些字段是下载链接脚本对“部分成功”结果的诊断信息。不能只传 downloads，
    # 否则界面仍能下载成功项，却无法告诉用户其余项目为什么被跳过。
    _SCRIPT_RESULT_METADATA = (
        "kb", "catalog_title", "target", "source", "file_size", "size_bytes", "size",
        "notes", "search_failures",
    )

    def _get_cached_result(self, software_id):
        """如果缓存有效则返回结果，否则返回 None。"""
        cached = self._check_cache.get(software_id)
        if cached is not None:
            result = cached['result']
            if time.time() - cached['timestamp'] < self._CACHE_TTL and not has_missing_download_sizes(result):
                return result
            self._check_cache.pop(software_id, None)
        return None

    @staticmethod
    def _record_partial_result(name, result):
        """记录脚本部分成功的详情，同时不影响成功下载项继续使用。

        参数：name 是软件下载项名称；result 是脚本返回的成功结果。
        返回值：无。副作用：将失败扩展名称和原因写入 WinBox 错误日志；不记录下载地址。
        """

        failures = result.get("search_failures") if isinstance(result, dict) else None
        if not isinstance(failures, list) or not failures:
            return
        details = []
        for entry in failures:
            if not isinstance(entry, dict):
                continue
            item_name = str(entry.get("name") or entry.get("slug") or "未命名项目").strip()
            reason = str(entry.get("error") or "未知原因").strip()
            details.append(f"{item_name}: {reason}")
        if details:
            record_message(
                f"{name}：部分下载链接获取成功；失败 {len(details)} 项；" + "；".join(details),
                source="version_check_partial",
            )

    def _set_cached_result(self, software_id, result):
        """只缓存完整的成功结果，不把暂时缺大小固定一小时。"""
        if result.get('success') and not has_missing_download_sizes(result):
            self._check_cache[software_id] = {'result': result, 'timestamp': time.time()}
        else:
            self._check_cache.pop(software_id, None)

    def invalidate_cache(self, software_id=None):
        """软件配置变更后清除缓存，下次检测强制重新运行。

        参数：
            software_id: 指定软件 ID 时只清除该软件缓存；为 None 时清除全部缓存。
        """
        if software_id is None:
            self._check_cache.clear()
        else:
            self._check_cache.pop(software_id, None)

    def cancel_check(self, software_id):
        """取消指定软件的版本检测，之后的脚本结果一律丢弃。

        参数：software_id 是软件 ID。
        返回值：无。
        副作用：只把该软件标记为取消；对排队未开始的和已在运行的检测都生效，
        已完成的检测调用本方法没有实际影响。
        调用限制：单项和批量检测共用同一取消标记，取消后需重新发起检测才能恢复。
        """
        self._cancelled_checks.add(software_id)

    def clear_cancel(self, software_id=None):
        """清除取消标记，供用户主动重新发起检测前调用。

        参数：software_id 为 None 时清除全部取消标记。
        返回值：无。
        副作用：仅移除取消标记，不涉及检测队列或缓存。
        调用限制：只在用户手动重新检测入口调用，避免旧的取消标记误丢弃新检测。
        """
        if software_id is None:
            self._cancelled_checks.clear()
        else:
            self._cancelled_checks.discard(software_id)

    def __init__(self, config_manager=None, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager or ConfigManager()
        self.script_runner = ScriptRunner(self, self.config_manager)
        self._pending = []
        self._running = False
        self._completed_count = 0
        self._batch_queue = []
        self._batch_active_count = 0
        self._pending_contexts = {}
        # 独立检测上下文，与 batch_check 的 _pending 分离，避免竞态。
        self._standalone_contexts = {}
        # 检测失败自动重试：最多重试次数和当前重试计数（software_id → 次数）。
        self._MAX_CHECK_RETRIES = 3
        self._RETRY_DELAY_MS = 2000
        self._retry_counts = {}
        # 用户取消的检测集合：脚本结果、重试和队列处理都以该集合为准跳过。
        self._cancelled_checks = set()

        self.script_runner.networkProgress.connect(self._on_network_progress)
        self.script_runner.scriptFinished.connect(self._on_script_finished)
        self.script_runner.scriptFailed.connect(self._on_script_failed)
        # 本地版本提取在后台线程完成，结果回到主线程继续检测流程。
        self.localVersionReady.connect(self._on_local_version_ready)
        self._activity_change_pending = False
        # 使用现有生命周期信号统一覆盖单项、批量、缓存命中、失败和重试分支。
        for signal in (self.checkStarted, self.checkCompleted, self.checkFailed, self.allChecksCompleted):
            signal.connect(self._queue_activity_changed)

    @property
    def is_busy(self):
        """供常驻运行时判断版本检测是否尚未结束。"""
        return self._running or bool(self._pending_contexts) or bool(self._standalone_contexts)

    def check_software_item(self, node):
        """同步检测单个软件项。返回结果字典。"""
        software_id = node.get("id", "")
        cached = self._get_cached_result(software_id)
        if cached is not None:
            self.checkStarted.emit(software_id)
            self.checkCompleted.emit(software_id, cached)
            return cached

        self.checkStarted.emit(software_id)
        result = {
            "software_id": software_id,
            "name": node.get("name", ""),
            "latest_version": None,
            "current_version": None,
            "download_url": None,
            "filename": None,
            "has_update": False,
            "error": None,
            "success": False,
        }
        current = self._get_current_version(node)
        result["current_version"] = current

        script_path = node.get("script", "")
        if not script_path:
            result["error"] = "未配置获取脚本"
            self.checkFailed.emit(software_id, result["error"])
            return result

        resolved_path = self.config_manager.resolve_path(script_path)
        script_type = node.get("script_type", "")
        latest_info = self.script_runner.run_script(
            str(resolved_path), script_type, download_mode=node.get("download_mode", "direct"), context_id=node.get("id", ""),
            allow_powershell_network=node.get("allow_powershell_network_for_bat", False)
        )
        script_name = resolved_path.name if resolved_path else script_path
        if latest_info is None:
            result["error"] = f"脚本执行失败（{script_name}）"
            self.checkFailed.emit(software_id, result["error"])
            return result
        if not latest_info.get("success", False):
            inner = latest_info.get("error") or latest_info.get("notes") or "脚本返回失败"
            result["error"] = f"{inner}（脚本: {script_name}）"
            self.checkFailed.emit(software_id, result["error"])
            return result

        self._record_partial_result(node.get("name", ""), latest_info)

        latest_version = str(latest_info.get("version", "") or "").strip()
        # 部分脚本输出 "url" 而非 "download_url"，两个字段都兼容。
        download_url = str(latest_info.get("download_url") or latest_info.get("url") or "").strip()
        filename = str(latest_info.get("filename", "") or "").strip()
        downloads = latest_info.get("downloads") or None
        if downloads is not None and isinstance(downloads, list) and len(downloads) > 0:
            download_url = download_url or downloads[0].get("url", "")
            filename = filename or (downloads[0].get("filename", "") if len(downloads) == 1 else "")
        result["latest_version"] = latest_version
        result["download_url"] = download_url
        result["filename"] = filename
        if downloads is not None:
            result["downloads"] = downloads
        # Windows 月度更新脚本返回的 Catalog 元数据要随检测结果保留，下载完成后
        # 会写到补丁包同目录，供更新扫描和安装前再次确认版本归属。
        for key in self._SCRIPT_RESULT_METADATA:
            if key in latest_info:
                result[key] = latest_info[key]

        if current and latest_version:
            result["has_update"] = is_newer_version(latest_version, current)
        elif latest_version:
            result["has_update"] = True
        result["success"] = True
        self._set_cached_result(software_id, result)
        self.checkCompleted.emit(software_id, result)
        return result

    def batch_check(self, nodes):
        """批量检测（异步且有并发上限）。

        每个节点的 architectures._selected_arch（如果有）作为该节点的架构参数。
        副作用：待检测项会进入内部队列，同时最多运行 _MAX_CONCURRENT_CHECKS 个脚本。
        """
        self._pending = list(nodes)
        self._running = True
        self._completed_count = 0
        self._batch_active_count = 0
        if not self._pending:
            self._running = False
            self.allChecksCompleted.emit()
            return
        self._batch_queue = [
            (node, node.get("_selected_arch") if isinstance(node, dict) else None)
            for node in self._pending
        ]
        self._start_next_batch_checks()

    def _start_next_batch_checks(self):
        """从批量队列补足检测脚本并发数。

        只能在主线程调用。每个任务开始前先增加运行计数，避免脚本路径缺失等同步完成
        分支在计数尚未更新时提前判定整批检测结束。
        """
        while (
            self._running
            and self._batch_queue
            and self._batch_active_count < self._MAX_CONCURRENT_CHECKS
        ):
            node, arch = self._batch_queue.pop(0)
            self._batch_active_count += 1
            self._check_single_async(node, arch=arch)

    def check_single_async(self, node, arch=None):
        """独立检测单个软件（异步），不干扰正在进行的 batch_check。

        arch：可选的架构参数，从节点配置读取时用选中架构。
        """
        self._check_single_async(node, standalone=True, arch=arch)

    def _check_single_async(self, node, standalone=False, arch=None):
        software_id = node.get("id", "")
        name = node.get("name", "")

        # 用户已取消该软件检测：不执行脚本、不返回缓存，直接结束这一项。
        # 批量项通过 _on_single_done 补一次完成计数，保证整批流程不被悬空卡住。
        if software_id in self._cancelled_checks:
            self._cleanup_cancelled_check(software_id, standalone)
            return

        cached = self._get_cached_result(software_id)
        if cached is not None:
            self.checkStarted.emit(software_id)
            self.checkCompleted.emit(software_id, cached)
            if not standalone:
                self._on_single_done()
            return

        contexts = self._standalone_contexts if standalone else self._pending_contexts
        try:
            self.checkStarted.emit(software_id)
            version_check = node.get("version_check", {})
            method = version_check.get("method", "none")

            # 非下载页调用也按当前系统和软件支持范围选择，不能依赖旧配置默认值。
            if arch is None:
                from modules.config_services.software_items_manager import SoftwareItemsConfigManager
                arch_config = SoftwareItemsConfigManager.normalize_architectures(
                    node.get("architectures")
                )
                arch = preferred_download_architecture(arch_config)

            # method 只控制"如何获取本地版本"，不影响是否运行下载脚本。
            # 即使 method 是 none 或 manual，只要配置了 script，就应该运行脚本获取最新版本信息。
            script_path = node.get("script", "")
            if not script_path:
                # 本地版本提取（exe 方式可能启动目标程序）放后台线程，避免卡住主线程。
                self._start_local_version_extraction(node, software_id, name, standalone, arch)
                return

            resolved_path = self.config_manager.resolve_path(script_path)
            script_type = node.get("script_type", "")
            # 本地版本提取可能启动目标 EXE（CLI fallback），必须在后台线程执行，
            # 完成后在主线程继续启动网络检测脚本，保持 UI 响应。
            contexts[software_id] = {
                "node": node, "current_version": None, "name": name,
                "script_path": str(resolved_path), "arch": arch,
                "network_generation": node.get("_network_generation"),
            }
            self._start_local_version_extraction(node, software_id, name, standalone, arch)
        except Exception as exc:
            self.checkCompleted.emit(software_id, {
                "software_id": software_id, "name": name,
                "latest_version": None, "current_version": None,
                "download_url": None, "filename": None,
                "has_update": False, "error": f"检测异常：{exc}", "success": False,
                "network_generation": node.get("_network_generation"),
            })
            if not standalone:
                self._on_single_done()

    def _start_local_version_extraction(self, node, software_id, name, standalone, arch):
        """在后台线程提取本地版本，避免 CLI fallback 启动目标 EXE 阻塞主线程。

        参数：node 是软件配置；software_id/name 用于定位上下文；standalone 表示是否
        独立检测；arch 是已解析的架构。返回值：无。
        副作用：启动一个 daemon 线程；结果通过 localVersionReady 信号回主线程。
        """

        thread = threading.Thread(
            target=self._extract_local_version_worker,
            args=(node, software_id, name, standalone, arch),
            daemon=True,
            name=f"winbox-local-version-{software_id}",
        )
        thread.start()

    def _extract_local_version_worker(self, node, software_id, name, standalone, arch):
        """线程内执行本地版本提取并通过信号返回。

        参数与 _start_local_version_extraction 一致。返回值：无。
        副作用：只做本地读取/启动目标程序查询版本，不接触 Qt 控件；
        完成后发出 localVersionReady 信号（自动排队回主线程）。
        """

        try:
            current = self._get_current_version(node)
        except Exception as exc:
            current = None
        self.localVersionReady.emit(software_id, current, node, standalone, arch)

    def _on_local_version_ready(self, software_id, current, node, standalone, arch):
        """主线程收到本地版本后继续检测：无脚本直接结束，有脚本则启动网络检测。

        参数：software_id 定位上下文；current 是本地版本；node 是软件配置；
        standalone 表示是否独立检测；arch 是架构。返回值：无。
        副作用：可能启动网络脚本线程或直接发完成信号。
        """

        # 本地版本提取完成期间用户已取消：清掉上下文，不让脚本再启动。
        if software_id in self._cancelled_checks:
            self._cleanup_cancelled_check(software_id, standalone)
            return

        name = node.get("name", "")
        contexts = self._standalone_contexts if standalone else self._pending_contexts
        script_path = node.get("script", "")
        if not script_path:
            result = {
                "software_id": software_id, "name": name,
                "latest_version": None, "current_version": current,
                "download_url": None, "filename": None,
                "has_update": False, "error": "未配置获取脚本", "success": False,
                "network_generation": node.get("_network_generation"),
            }
            self.checkCompleted.emit(software_id, result)
            if not standalone:
                self._on_single_done()
            return

        resolved_path = self.config_manager.resolve_path(script_path)
        script_type = node.get("script_type", "")
        ctx = contexts.get(software_id)
        if ctx is None:
            contexts[software_id] = {
                "node": node, "current_version": current, "name": name,
                "script_path": str(resolved_path), "arch": arch,
                "network_generation": node.get("_network_generation"),
            }
        else:
            ctx["current_version"] = current
        self.script_runner.run_script_async(
            str(resolved_path), script_type, arch=arch, download_mode=node.get("download_mode", "direct"), context_id=node.get("id", ""),
            allow_powershell_network=node.get("allow_powershell_network_for_bat", False)
        )

    def _on_network_progress(self, software_id, message, level):
        """将后台通道消息按软件 ID 转发，避免共用脚本时串台。"""
        if software_id and software_id not in self._cancelled_checks:
            self.checkNetworkProgress.emit(software_id, message, level)

    def _on_script_finished(self, path, result):
        # 先查批量上下文，再查独立上下文。
        ctx = self._find_context(path)
        is_standalone = False
        if ctx is None:
            ctx = self._find_standalone_context(path)
            is_standalone = True
        if ctx is None:
            self.checkFailed.emit("", "内部错误：检测上下文丢失")
            return
        software_id = self._find_software_id_by_script(path)
        if software_id is None:
            software_id = self._find_standalone_id_by_script(path)
        if software_id is None:
            self.checkFailed.emit("", "内部错误：找不到软件 ID")
            return

        # 用户已取消该检测：丢弃脚本结果，不做重试也不通知界面。
        if software_id in self._cancelled_checks:
            self._cleanup_cancelled_check(software_id, is_standalone)
            return

        # 脚本成功 → 清除重试计数，完成。
        if result.get("success", False):
            self._retry_counts.pop(software_id, None)
            if is_standalone:
                self._standalone_contexts.pop(software_id, None)
            else:
                self._pending_contexts.pop(software_id, None)

            current = ctx["current_version"]
            name = ctx["name"]
            self._record_partial_result(name, result)
            latest_version = str(result.get("version", "") or "").strip()
            download_url = str(result.get("download_url") or result.get("url") or "").strip()
            filename = str(result.get("filename", "") or "").strip()
            downloads = result.get("downloads") or None
            if downloads is not None and isinstance(downloads, list) and len(downloads) > 0:
                download_url = download_url or downloads[0].get("url", "")
                filename = filename or (downloads[0].get("filename", "") if len(downloads) == 1 else "")

            has_update = False
            if current and latest_version:
                has_update = is_newer_version(latest_version, current)
            elif latest_version:
                has_update = True

            r = {
                "software_id": software_id, "name": name,
                "latest_version": latest_version, "current_version": current,
                "download_url": download_url, "filename": filename,
                "has_update": has_update, "error": None, "success": True,
                "network_generation": ctx.get("network_generation"),
            }
            if downloads is not None:
                r["downloads"] = downloads
            # 与同步检测路径保持一致，不能在异步批量检测时丢失更新包归属元数据。
            for key in self._SCRIPT_RESULT_METADATA:
                if key in result:
                    r[key] = result[key]

            # 检测本地安装 exe 的架构
            node = ctx.get("node", {})
            local_exe_path = _find_local_exe_path(node)
            if local_exe_path:
                local_arch = detect_exe_architecture(local_exe_path)
                if local_arch:
                    r["local_arch"] = local_arch

            self._set_cached_result(software_id, r)
            self.checkCompleted.emit(software_id, r)
            if not is_standalone:
                self._on_single_done()
            return

        # 脚本失败 → 尝试重试
        if self._try_retry(
            software_id,
            ctx,
            is_standalone,
            retryable=result.get("retryable") is not False,
        ):
            return

        # 重试次数用完 → 报告失败
        self._retry_counts.pop(software_id, None)
        if is_standalone:
            self._standalone_contexts.pop(software_id, None)
        else:
            self._pending_contexts.pop(software_id, None)
        r = {
            "software_id": software_id, "name": ctx["name"],
            "latest_version": None, "current_version": ctx["current_version"],
            "download_url": None, "filename": None,
            "has_update": False,
            "error": (result.get("error") or result.get("notes") or "脚本返回失败"), "success": False,
            "network_generation": ctx.get("network_generation"),
        }
        # 在错误信息后追加脚本文件名，方便定位问题
        script_file = Path(ctx.get("script_path", "")).name
        if script_file:
            r["error"] = f"{r['error']}（脚本: {script_file}）"
        self.checkCompleted.emit(software_id, r)
        if not is_standalone:
            self._on_single_done()

    def _on_script_failed(self, path, error):
        software_id = self._find_software_id_by_script(path)
        is_standalone = False
        if software_id is None:
            software_id = self._find_standalone_id_by_script(path)
            is_standalone = True
        if software_id is None:
            return

        # 用户已取消该检测：丢弃失败结果，不触发代理自动重试。
        if software_id in self._cancelled_checks:
            self._cleanup_cancelled_check(software_id, is_standalone)
            return

        ctx = self._find_standalone_context(path) if is_standalone else None
        if ctx is None:
            ctx = self._find_context(path)
        if ctx is None:
            ctx = {"node": {}, "current_version": None, "name": "", "script_path": str(path)}

        # 进程级失败 → 尝试重试
        if self._try_retry(software_id, ctx, is_standalone):
            return

        # 重试次数用完 → 报告失败
        self._retry_counts.pop(software_id, None)
        if is_standalone:
            self._standalone_contexts.pop(software_id, None)
        else:
            self._pending_contexts.pop(software_id, None)
        self.checkCompleted.emit(software_id, {
            "software_id": software_id, "name": ctx.get("name", ""),
            "latest_version": None, "current_version": ctx.get("current_version"),
            "download_url": None, "filename": None,
            "has_update": False,
            "error": f"{error}（脚本: {Path(path).name}）", "success": False,
            "network_generation": ctx.get("network_generation"),
        })
        if not is_standalone:
            self._on_single_done()

    def _cleanup_cancelled_check(self, software_id, is_standalone):
        """清除一个已取消检测的全部状态，保持批量计数正确。

        参数：software_id 是软件 ID；is_standalone 表示该项是否为独立检测。
        返回值：无。
        副作用：移除重试计数、取消标记和对应上下文；批量项补一次完成计数
        （_on_single_done），使整批流程不会因这项取消而悬空或提前结束。
        调用限制：只能在主线程调用；调用后该软件可被用户重新发起检测。
        """
        self._retry_counts.pop(software_id, None)
        self._cancelled_checks.discard(software_id)
        if is_standalone:
            self._standalone_contexts.pop(software_id, None)
            self._queue_activity_changed()
            return
        self._pending_contexts.pop(software_id, None)
        self._on_single_done()

    def _try_retry(self, software_id, ctx, is_standalone, retryable=True):
        """尝试自动重试代理模式检测。

        参数：software_id 是软件 ID；ctx 是本次检测上下文；is_standalone 标识单项检测。
        retryable 表示脚本是否明确允许重试，默认 True 保持普通脚本原有策略。
        返回值：True 表示已安排重试，False 表示应立即报告失败。
        副作用：仅代理模式会延迟重新执行脚本。直连模式失败必须立即交给界面显示
        “重试”和“切换代理”，不能在后台自动切换或重复尝试。脚本已明确标记为不可重试
        时（例如 Catalog 通道不可达）直接结束，避免无意义占满批量检测队列。
        """

        if not retryable:
            return False
        mode = str(ctx.get("node", {}).get("download_mode", "direct") or "direct").lower()
        if mode != "proxy":
            return False
        count = self._retry_counts.get(software_id, 0)
        if count >= self._MAX_CHECK_RETRIES:
            return False
        self._retry_counts[software_id] = count + 1
        name = ctx.get("name", "")
        self.checkRetrying.emit(software_id, name, count + 1)
        node = ctx.get("node", {})
        arch = ctx.get("arch")
        QTimer.singleShot(
            self._RETRY_DELAY_MS,
            lambda n=node, a=arch, s=is_standalone: self._check_single_async(
                n,
                arch=a,
                standalone=s,
            ),
        )
        return True

    def _on_single_done(self):
        """记录一个批量任务结束，并继续提交排队任务或发射整批完成信号。"""
        if self._batch_active_count:
            self._batch_active_count -= 1
        self._completed_count += 1
        if self._completed_count >= len(self._pending):
            self._running = False
            self._pending = []
            self._batch_queue.clear()
            self._batch_active_count = 0
            self._pending_contexts.clear()
            self.allChecksCompleted.emit()
        else:
            self._start_next_batch_checks()

    def _queue_activity_changed(self, *args):
        """把检测活动变化合并到下一轮事件循环后通知常驻运行时。

        参数：args 兼容检测信号的 ID、结果或错误文本。
        返回值：无。
        副作用：延迟发射 activityChanged，使接收方看到上下文增删后的最终 busy 状态。
        """
        if self._activity_change_pending:
            return
        self._activity_change_pending = True
        QTimer.singleShot(0, self._emit_activity_changed)

    def _emit_activity_changed(self):
        """发射合并后的版本检测忙闲状态通知。"""
        self._activity_change_pending = False
        self.activityChanged.emit()

    def _get_current_version(self, node):
        version_check = node.get("version_check", {})
        method = version_check.get("method", "none")
        if method == "manual":
            return LocalVersionExtractor.from_manual(version_check.get("manual_version", ""))
        elif method == "exe":
            exe_paths = _version_check_exe_paths(version_check)
            allow_cli = self.config_manager.bool_value(version_check.get("allow_cli_fallback", "true"))
            found_exe = False
            for raw_path in exe_paths:
                exe_path = self.config_manager.resolve_path(raw_path)
                if not exe_path.is_file():
                    continue
                found_exe = True
                # exe 检测默认只读取文件版本资源，不启动目标程序。
                version = LocalVersionExtractor.from_exe(str(exe_path))
                if version:
                    return version
                # 命令行 fallback 会真实启动目标 EXE。
                # 只有配置明确允许时才执行；读不到则继续尝试下一个 EXE 路径。
                if allow_cli:
                    version = LocalVersionExtractor.from_cli(str(exe_path))
                    if version:
                        return version
            if found_exe:
                return "无法使用exe读取"
            return "未检测到本地安装的exe文件"
        elif method == "file":
            file_path = self.config_manager.resolve_path(version_check.get("version_file", ""))
            pattern = version_check.get("version_pattern", "")
            return LocalVersionExtractor.from_file(str(file_path), pattern)
        elif method == "script":
            script_path = version_check.get("version_script", "")
            script_type = version_check.get("version_script_type", "python")
            if not script_path:
                return None
            resolved = self.config_manager.resolve_path(script_path)
            if not resolved or not resolved.is_file():
                return None
            try:
                # 版本脚本也可能联网，必须复用 ScriptRunner 的通道策略，避免
                # proxy 软件在本地版本读取阶段绕过 WinBox 代理限制直接出站。
                data = self.script_runner.run_script(
                    str(resolved),
                    script_type,
                    timeout_ms=15000,
                    download_mode=node.get("download_mode", "direct"), context_id=node.get("id", ""),
                )
                if isinstance(data, dict) and data.get("success") and data.get("version"):
                    return str(data["version"]).strip()
            except Exception:
                pass
            return None

    def _find_software_id_by_script(self, script_path):
        script_str = str(script_path)
        for sid, ctx in self._pending_contexts.items():
            if ctx.get("script_path") == script_str:
                return sid
        return None

    def _find_context(self, script_path):
        script_str = str(script_path)
        for sid, ctx in self._pending_contexts.items():
            if ctx.get("script_path") == script_str:
                return ctx
        return None

    def _find_standalone_id_by_script(self, script_path):
        script_str = str(script_path)
        for sid, ctx in self._standalone_contexts.items():
            if ctx.get("script_path") == script_str:
                return sid
        return None

    def _find_standalone_context(self, script_path):
        script_str = str(script_path)
        for sid, ctx in self._standalone_contexts.items():
            if ctx.get("script_path") == script_str:
                return ctx
        return None
