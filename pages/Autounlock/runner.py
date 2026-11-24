import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from PyQt6.QtCore import pyqtSignal, QObject

from .utils import (
    _get_fastboot_path, _get_unlock_dir, _run_command, _sign_identifier_token,
    _get_project_root
)


class UnlockSignals(QObject):
    log = pyqtSignal(str, str, bool)    # (device_sn, message, is_error)
    prompt = pyqtSignal(str, str)       # (device_sn, message) 红色高亮提醒
    finished = pyqtSignal(str, bool, str)  # (device_sn, success, message)


class UnlockWaveGate:
    """Stagger unlock-command dispatch across devices in a batch.

    The unlock confirmation appears on the device screen and waits for a
    volume-key press. With four devices the operator cannot react to every
    prompt at once, so devices are split into waves of `batch_size`
    following the order of the selected device list. Wave 0 sends its
    unlock commands together as soon as the devices reach the unlock step;
    each later wave waits `interval` seconds after wave 0, leaving the
    operator time to confirm the previous pair.
    """

    def __init__(self, device_count, batch_size=2, interval=5.0, start_timeout=20.0):
        self._batch_size = max(1, int(batch_size))
        self._interval = max(0.0, float(interval))
        # If no wave-0 device ever reaches the unlock step (already
        # unlocked or failed early), later waves must not block forever.
        self._start_timeout = max(0.0, float(start_timeout))
        self._wave0_expected = min(self._batch_size, max(0, int(device_count)))
        self._lock = threading.Lock()
        self._wave0_start = None
        self._abandoned = set()     # wave-0 device indices that will not send

    @property
    def batch_size(self):
        return self._batch_size

    @property
    def interval(self):
        return self._interval

    def wave_for(self, device_index):
        return max(0, int(device_index)) // self._batch_size

    def _mark_wave0_start(self):
        with self._lock:
            if self._wave0_start is None:
                self._wave0_start = time.monotonic()

    def abandon(self, device_index):
        """Mark a wave-0 device that will not dispatch an unlock command.

        Devices that are already unlocked, fail before the unlock step or
        are skipped as busy never reach `wait_turn`. Once every wave-0
        device is gone, later waves must not wait for a start that will
        never happen.
        """
        index = max(0, int(device_index))
        if index >= self._batch_size:
            return
        with self._lock:
            self._abandoned.add(index)
            if self._wave0_start is None and \
                    len(self._abandoned) >= self._wave0_expected:
                # No first-wave prompt will ever appear: let later waves
                # dispatch without the extra delay.
                self._wave0_start = time.monotonic() - self._interval

    def wait_turn(self, device_index, cancelled=lambda: False):
        """Block until this device may dispatch its unlock command.

        Returns True when the command may be sent, False when the operation
        was cancelled while waiting.
        """
        if self._interval <= 0:
            return not cancelled()

        wave = self.wave_for(device_index)
        if wave == 0:
            self._mark_wave0_start()
            return not cancelled()

        give_up_at = time.monotonic() + self._start_timeout
        while True:
            with self._lock:
                wave0_start = self._wave0_start
            if wave0_start is not None:
                break
            if cancelled():
                return False
            if time.monotonic() >= give_up_at:
                return not cancelled()
            time.sleep(0.1)

        dispatch_at = wave0_start + wave * self._interval
        while True:
            if cancelled():
                return False
            remaining = dispatch_at - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.1, remaining))


class UnlockRunner:
    """Runs unlock operations in a background thread."""

    def __init__(self, signals, device_sn, adb_path, pem_path=None, log_file=None, log_path=None,
                 unlock_gate=None, unlock_index=0):
        self.signals = signals
        self.device_sn = device_sn
        self.adb_path = adb_path
        self.pem_path = pem_path
        self._cancelled = False
        self._log_file = log_file       # session-scoped file handle (owned by Autounlock)
        self._log_path = log_path
        self._owns_log_file = False     # True only when we created the file ourselves
        self._unlock_gate = unlock_gate  # shared wave gate for multi-device unlocks
        self._unlock_index = unlock_index

    def cancel(self):
        self._cancelled = True

    def _open_log(self):
        """Use session-scoped log file if provided; otherwise create a new one."""
        if self._log_file is not None:
            self._write_to_file(f"\n--- 新操作开始: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ---")
            return

        log_dir = os.path.join(_get_project_root(), 'logs')
        os.makedirs(log_dir, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_sn = self.device_sn.replace(':', '_').replace('/', '_')
        self._log_path = os.path.join(log_dir, f'{safe_sn}_{ts}.log')
        self._log_file = open(self._log_path, 'w', encoding='utf-8')
        self._owns_log_file = True
        self._write_to_file(f"=== 日志文件: {self._log_path} ===")
        self._write_to_file(f"设备号: {self.device_sn}")
        self._write_to_file(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")

    def _write_to_file(self, msg):
        if self._log_file:
            self._log_file.write(msg + '\n')
            self._log_file.flush()

    def _close_log(self):
        """Close log file only if we created it; session-scoped files are managed externally."""
        if self._owns_log_file and self._log_file:
            self._log_file.close()
        self._log_file = None

    # Harmless fastboot noise — still logged but not treated as errors
    _FASTBOOT_NOISE = [
        "Invalid sparse file format at header magic",
    ]

    def _log(self, msg, is_error=False):
        if not self._cancelled:
            self.signals.log.emit(self.device_sn, msg, is_error)
        self._write_to_file(msg)

    def _prompt(self, msg):
        """Emit a red highlighted alert to the UI log (no FAILED prefix)."""
        if not self._cancelled:
            self.signals.prompt.emit(self.device_sn, msg)
        self._write_to_file(msg)

    def _log_clean(self, msg):
        """Log fastboot output, highlighting any non-OKAY lines in red."""
        if not msg:
            return
        for line in msg.split('\n'):
            stripped = line.strip()
            if not stripped:
                continue
            if any(noise in stripped for noise in self._FASTBOOT_NOISE):
                self._log(stripped)
                continue
            if re.search(r'\b(OKAY|FAILED|FAIL)\b', stripped, re.IGNORECASE):
                if not re.search(r'\bOKAY\b', stripped, re.IGNORECASE):
                    self._log(stripped, is_error=True)
                else:
                    self._log(stripped)
            else:
                self._log(stripped)

    def _run(self, cmd, timeout=30, log_cmd=True, cwd=None):
        if log_cmd:
            if isinstance(log_cmd, str):
                self._log(f"> {log_cmd}")
            else:
                # 完整命令单行输出，避免文件参数换行后看起来像没传参
                self._log(f"> {' '.join(cmd)}")
        return _run_command(cmd, timeout, cwd=cwd)

    def _get_fastboot_serials(self, fastboot):
        """Return serials of devices in fastboot/fastbootd mode.

        Newer platform-tools report fastbootd devices with state `fastbootd`,
        while the bundled fastboot 29 reports them as `fastboot`.
        """
        rc, out, err = self._run([fastboot, 'devices'], timeout=10)
        serials = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].lower() in ('fastboot', 'fastbootd'):
                serials.append(parts[0])
        return serials

    def _detect_mode(self, fastboot):
        """Detect device mode from the state column of each tool's output:
        - adb devices:      `<serial>  device`
        - fastboot devices: `<serial>  fastboot`

        The serial must match exactly: a different serial in fastboot is a
        different physical device and must never be treated as the target.
        Returns (mode, serial); mode is 'adb', 'fastboot' or None.
        """
        adb_states = {}
        if self.adb_path:
            rc, out, err = self._run([self.adb_path, 'devices'], timeout=10)
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] != 'offline':
                    adb_states[parts[0]] = parts[1]

        if adb_states.get(self.device_sn) == 'device':
            return 'adb', self.device_sn
        if self.device_sn in self._get_fastboot_serials(fastboot):
            return 'fastboot', self.device_sn
        return None, None

    def _check_unlocked_via_adb(self):
        """Check the bootloader lock state via adb before rebooting.

        `getprop ro.boot.flash.locked` returns 0 when unlocked, 1 when locked.
        Returns True (unlocked), False (locked) or None (cannot determine).
        """
        if not self.adb_path:
            return None
        rc, out, err = self._run(
            [self.adb_path, '-s', self.device_sn, 'shell', 'getprop',
             'ro.boot.flash.locked'],
            timeout=10,
        )
        value = (out + err).strip()
        if rc == 0 and value == '0':
            self._log("ADB 检查: ro.boot.flash.locked=0，设备已解锁 ✓")
            return True
        if rc == 0 and value == '1':
            self._log("ADB 检查: ro.boot.flash.locked=1，设备处于锁定状态")
            return False
        self._log(f"[WARNING] 无法通过 ADB 确认解锁状态 (返回: {value!r})，继续执行")
        return None

    @staticmethod
    def _unlock_success_from_output(combined):
        """Return True when the unlock command output proves success.

        - MTK bootloader: `(bootloader) Unlock auth ok!`
        - SPD bootloader: `unlocking bootloader ... OKAY`
        """
        if re.search(r'unlock auth ok', combined, re.IGNORECASE):
            return True
        if re.search(r'unlocking bootloader', combined, re.IGNORECASE) \
                and re.search(r'\bOKAY\b', combined, re.IGNORECASE):
            return True
        return False

    def _wait_unlock_turn(self):
        """Wait for this device's wave before sending the unlock command.

        Devices are paired in the order they were selected: the first pair
        dispatches together, and each later pair waits for the interval so
        the operator can press the volume key on the previous pair first.
        """
        if self._unlock_gate is None:
            return True
        wave = self._unlock_gate.wave_for(self._unlock_index)
        if wave > 0 and self._unlock_gate.interval > 0:
            self._log(
                f"[排队] 第 {wave + 1} 批设备：等待前一批解锁命令下发后 "
                f"{self._unlock_gate.interval:g}s 再发送解锁命令..."
            )
        return self._unlock_gate.wait_turn(
            self._unlock_index, cancelled=lambda: self._cancelled
        )

    def _run_unlock_once(self, cmd, cmd_timeout=60):
        """Send the unlock command exactly once.

        This only sends the command and logs its output — for both MTK and
        展讯 the result is judged afterwards by `_verify_unlocked_via_erase`
        (erase userdata).

        The command is NEVER retried or resent: it can block while waiting for
        the volume-key confirmation, and a second `flashing unlock` while that
        flow is still pending interrupts the bootloader and can leave the
        device in an undefined state.
        """
        if self._cancelled:
            return False
        if not self._wait_unlock_turn():
            return None

        # 红色高亮提醒：解锁确认提示会出现在设备屏幕上，需立即按音量键
        self._prompt("请注意设备解锁提示，按音量上键或音量下键解锁！")
        self._log(f"[执行] fastboot {' '.join(cmd[3:])}...")
        # Give the user time to press the volume key and the bootloader
        # time to finish the auth flow (~10s on MTK).
        rc, out, err = self._run(cmd, timeout=cmd_timeout)
        combined = (out + err).strip()
        if combined:
            self._log(combined)
        lowered = combined.lower()

        if 'Bootloader can not been unlocked repeatly' in combined:
            self._log("[INFO] bootloader 返回“不可重复解锁”标志，"
                      "最终以 erase userdata 验证为准")
            return True
        if self._unlock_success_from_output(combined):
            self._log("[INFO] 解锁命令返回成功标志，等待 erase userdata 验证...")
            return True
        if re.search(r'unrecognized command|unknown command|not supported', lowered):
            self._log("[ERROR] bootloader 不支持该解锁命令，"
                      "请确认设备已进入 bootloader 界面，或该机型需要厂商解锁工具", is_error=True)
            return False
        if re.search(r'\bfailed\b|\bfail\b', lowered):
            self._log("[ERROR] 解锁命令执行失败（仅下发一次，不再重试）", is_error=True)
            return False
        if rc == -1:
            self._log("[提示] 等待设备确认超时（用户可能尚未按键或设备正在重启）；"
                      "解锁命令仅下发一次，不再重发，请查看设备屏幕确认")
            return None

        # A bare OKAY is NOT proof of success — only the explicit unlock-auth
        # output counts. Without it the outcome stays unconfirmed.
        self._log("[WARNING] 输出中未出现解锁成功标志（如 (bootloader) Unlock auth ok!）；"
                  "本次仅下发一次，不再重发，请查看设备屏幕确认")
        return None

    def _verify_unlocked_via_erase(self, fastboot, wait_timeout=60):
        """Judge the unlock result solely by `fastboot erase userdata`.

        A bootloader that is still locked rejects the erase:
        - SPD: `Flashing Lock Flag is locked. Please unlock it first!`
        - MTK: `No support by lock control`
        Once the unlock has taken effect the erase succeeds (OKAY).

        Returns True (unlocked), False (locked) or None (cannot determine).
        Waits for the device to (re)appear in fastboot first, since some
        devices reboot right after the unlock command.
        """
        if self._cancelled:
            return None
        start = time.time()
        while self.device_sn not in self._get_fastboot_serials(fastboot):
            if self._cancelled:
                return None
            if time.time() - start >= wait_timeout:
                self._log("[WARNING] 设备未回到 fastboot 模式，"
                          "无法用 erase userdata 验证解锁状态")
                return None
            time.sleep(0.5)

        self._log("执行 erase userdata 验证解锁状态...")
        rc, out, err = self._run(
            [fastboot, '-s', self.device_sn, 'erase', 'userdata'],
            timeout=60,
        )
        combined = (out + err).strip()
        lowered = combined.lower()
        if rc == -1:
            self._log("[WARNING] erase userdata 超时/设备无响应，设备可能正在重启；"
                      "请重启手机后确认是否已解锁", is_error=True)
            return None
        if re.search(r'flashing lock flag is locked|unlock it first'
                     r'|in\s+lock(?:ed)?\s+state|no support by lock control',
                     lowered):
            self._log("验证: erase userdata 被拒绝 — bootloader 仍处于锁定状态 ✗",
                      is_error=True)
            return False
        if re.search(r"erasing\s+'?userdata'?[^\n]*\bokay\b", lowered):
            self._log("验证: erase userdata 成功 — 设备已解锁 ✓")
            return True
        if combined:
            self._log(f"[DEBUG] erase userdata 返回: {combined}")
        return None

    def run_mtk_unlock(self):
        """MTK unlock: adb reboot bootloader -> fastboot flashing unlock"""
        self._open_log()
        try:
            fastboot = _get_fastboot_path()
            if not fastboot:
                self._done(False, "未找到 fastboot 工具，请将 fastboot 放入 unlock/ 目录")
                return

            self._log("=== MTK 解锁开始 ===")
            self._log("步骤 1/3: 判断设备模式并重启到 bootloader...")
            mode, serial = self._detect_mode(fastboot)
            if mode == 'adb':
                if self._check_unlocked_via_adb() is True:
                    self._done(True, "设备已解锁，无需重复解锁")
                    return
                self._log("设备处于 ADB 模式 (device)，执行 adb reboot bootloader...")
                rc, out, err = self._run(
                    [self.adb_path, '-s', self.device_sn, 'reboot', 'bootloader']
                )
                if rc != 0 and err:
                    self._log(f"[WARNING] adb reboot bootloader: {err.strip()}")
            elif mode == 'fastboot':
                # 设备已在 fastboot/fastbootd 时先查一次：已解锁就绝不再下发解锁命令
                if self._check_device_unlocked(fastboot, 'mtk') is True:
                    self._done(True, "设备已解锁，无需重复解锁")
                    return
                self._log(
                    f"设备处于 fastboot 模式 (fastboot)，序列号: {serial}，"
                    f"执行 fastboot reboot bootloader 进入 bootloader 界面..."
                )
                rc, out, err = self._run(
                    [fastboot, '-s', serial, 'reboot', 'bootloader'], timeout=30
                )
                if rc != 0:
                    self._log(f"[WARNING] fastboot reboot bootloader: {(err or out).strip()}")
                    rc, out, err = self._run(
                        [fastboot, '-s', serial, 'reboot-bootloader'], timeout=30
                    )
                    if rc != 0:
                        self._log(f"[WARNING] fastboot reboot-bootloader: {(err or out).strip()}")
                # 命令返回后设备才开始重启，等它离开当前 fastboot 实例
                for _ in range(30):
                    if self._cancelled:
                        return
                    time.sleep(0.1)
            else:
                self._done(False, "未检测到设备 (ADB 状态 device / fastboot 状态 fastboot)")
                return

            self._log("步骤 2/3: 等待 fastboot 设备就绪...")
            if not self._wait_fastboot_device(120):
                self._done(False, "等待 fastboot 设备超时")
                return

            self._log("步骤 3/3: 执行解锁并验证...")
            if self._check_device_unlocked(fastboot, 'mtk') is True:
                self._done(True, "设备已解锁，无需重复解锁")
                return

            cmd = [fastboot, '-s', self.device_sn, 'flashing', 'unlock']
            self._run_unlock_once(cmd, cmd_timeout=40)
            # 解锁是否成功，完全以 erase userdata 的结果为准
            result = self._verify_unlocked_via_erase(fastboot)
            if result is True:
                self._done(True, "MTK 解锁完成")
            elif result is None:
                self._done(False, "MTK 解锁结果无法确认: 解锁命令已执行（仅一次），"
                                  "设备可能正在重启，请查看设备屏幕/重启后确认")
            else:
                self._done(False, "MTK 解锁失败: 设备仍未解锁，请检查设备状态后重试")
        except Exception as e:
            self._done(False, f"MTK 解锁异常: {e}")

    def run_spd_unlock(self):
        """Spreadtrum unlock: get token -> sign -> flashing unlock_bootloader"""
        self._open_log()
        try:
            fastboot = _get_fastboot_path()
            unlock_dir = _get_unlock_dir()

            if not fastboot:
                self._done(False, "未找到 fastboot 工具，请将 fastboot 放入 unlock/ 目录")
                return

            pem = self.pem_path
            if not pem or not os.path.isfile(pem):
                default_pem = os.path.join(unlock_dir, 'rsa4096_vbmeta.pem')
                if os.path.isfile(default_pem):
                    pem = default_pem
                    self._log(f"[INFO] 未选择 PEM 文件，使用默认: {default_pem}")
                else:
                    self._done(False, "未选择展讯解锁文件(.pem)，请先选择 PEM 文件")
                    return

            sign_bin = os.path.join(unlock_dir, f'sign_{self.device_sn.replace(":", "_")}.bin')

            self._log("=== 展讯解锁开始 ===")
            self._log(f"使用 PEM: {pem}")

            self._log("步骤 1/5: 重启到 bootloader 模式...")
            if self._check_fastboot_device(fastboot):
                self._log("设备已在 fastboot 模式，跳过 adb reboot")
            else:
                if self._check_unlocked_via_adb() is True:
                    self._done(True, "设备已解锁，无需重复解锁")
                    return
                rc, out, err = self._run([self.adb_path, '-s', self.device_sn, 'reboot', 'bootloader'])
                if rc != 0 and err:
                    self._log(f"[WARNING] adb reboot bootloader: {err.strip()}")

            self._log("步骤 2/5: 等待 fastboot 设备就绪...")
            if not self._wait_fastboot_device(120):
                self._done(False, "等待 fastboot 设备超时")
                return

            # 进入 bootloader 后再确认一次：已解锁则不再下发解锁命令
            if self._check_device_unlocked(
                    fastboot, 'spd', unknown_is_unlocked=False) is True:
                self._done(True, "设备已解锁，无需重复解锁")
                return

            self._log("步骤 3/5: 获取 identifier token...")
            token = self._get_identifier_token(fastboot)
            if not token:
                self._done(False, "获取 identifier token 失败（设备可能不支持展讯解锁命令）")
                return
            self._log(f"获取到 token (长度: {len(token)})")

            self._log("步骤 4/5: 签名 token...")
            try:
                self._sign_token(token, pem, sign_bin)
                self._log("签名完成")
            except Exception as e:
                self._log(f"[ERROR] 签名失败: {e}")
                self._done(False, "签名 token 失败")
                return

            self._log("步骤 5/5: 执行解锁并验证...")

            cmd = [fastboot, '-s', self.device_sn, 'flashing', 'unlock_bootloader', sign_bin]
            self._run_unlock_once(cmd)
            # 解锁是否成功，完全以 erase userdata 的结果为准
            result = self._verify_unlocked_via_erase(fastboot)
            if result is True:
                self._done(True, "展讯解锁完成")
            elif result is None:
                self._done(False, "展讯解锁结果无法确认: 解锁命令已执行（仅一次），"
                                  "设备可能正在重启，请查看设备屏幕/重启后确认")
            else:
                self._done(False, "展讯解锁失败: 设备仍未解锁，请检查设备状态后重试")

            try:
                os.remove(sign_bin)
            except OSError:
                pass
        except Exception as e:
            self._done(False, f"展讯解锁异常: {e}")

    def resend_unlock(self, platform):
        """Re-send the unlock command once, without rebooting (manual retry).

        Triggered per device by the 「重新发送解锁命令」 button. The unlock
        confirmation only appears in the bootloader, so the device must
        already be in fastboot/bootloader mode; this neither reboots the
        device nor re-runs the full unlock flow. Success is still judged by
        `fastboot erase userdata`, the same as the full flow.
        """
        self._open_log()
        label = 'MTK' if platform == 'mtk' else '展讯'
        try:
            fastboot = _get_fastboot_path()
            if not fastboot:
                self._done(False, "未找到 fastboot 工具，请将 fastboot 放入 unlock/ 目录")
                return

            self._log(f"=== 重新发送{label}解锁命令 ===")

            if self.device_sn not in self._get_fastboot_serials(fastboot):
                self._log("[ERROR] 设备不在 fastboot/bootloader 模式，无法重发解锁命令；"
                          "请先执行解锁让设备进入 bootloader 后再试", is_error=True)
                self._done(False, "设备不在 fastboot 模式，无法重发解锁命令")
                return

            if platform == 'spd':
                pem = self.pem_path
                if not pem or not os.path.isfile(pem):
                    default_pem = os.path.join(_get_unlock_dir(), 'rsa4096_vbmeta.pem')
                    if os.path.isfile(default_pem):
                        pem = default_pem
                        self._log(f"[INFO] 未选择 PEM 文件，使用默认: {default_pem}")
                    else:
                        self._done(False, "未选择展讯解锁文件(.pem)，请先选择 PEM 文件")
                        return
                self._log(f"使用 PEM: {pem}")

                sign_bin = os.path.join(
                    _get_unlock_dir(),
                    f'sign_{self.device_sn.replace(":", "_")}.bin')
                token = self._get_identifier_token(fastboot)
                if not token:
                    self._done(False, "获取 identifier token 失败（设备可能不支持展讯解锁命令）")
                    return
                self._log(f"获取到 token (长度: {len(token)})")
                try:
                    self._sign_token(token, pem, sign_bin)
                    self._log("签名完成")
                except Exception as e:
                    self._log(f"[ERROR] 签名失败: {e}")
                    self._done(False, "签名 token 失败")
                    return

                self._run_unlock_once(
                    [fastboot, '-s', self.device_sn, 'flashing',
                     'unlock_bootloader', sign_bin])
                try:
                    os.remove(sign_bin)
                except OSError:
                    pass
            else:
                self._run_unlock_once(
                    [fastboot, '-s', self.device_sn, 'flashing', 'unlock'],
                    cmd_timeout=40)

            result = self._verify_unlocked_via_erase(fastboot)
            if result is True:
                self._done(True, f"{label} 解锁完成")
            elif result is None:
                self._done(False, f"{label} 解锁结果无法确认: 解锁命令已重发一次，"
                                  "设备可能正在重启，请查看设备屏幕/重启后确认")
            else:
                self._done(False, f"{label} 解锁失败: 设备仍未解锁，请检查设备状态后重试")
        except Exception as e:
            self._done(False, f"重发解锁命令异常: {e}")

    def _wait_fastboot_device(self, timeout_sec):
        fastboot = _get_fastboot_path()
        if not fastboot:
            return False
        start = time.monotonic()
        next_log = 0
        # Poll frequently so devices of the same batch are detected at
        # nearly the same time; keep the wait message at a 3s cadence.
        while not self._cancelled and time.monotonic() - start < timeout_sec:
            if self.device_sn in self._get_fastboot_serials(fastboot):
                self._log(f"检测到 fastboot 设备: {self.device_sn} fastboot")
                return True
            elapsed = int(time.monotonic() - start)
            if elapsed >= next_log:
                self._log(f"等待 fastboot 设备... ({elapsed}s)")
                next_log = elapsed + 3
            time.sleep(0.5)
        return False

    def _get_identifier_token(self, fastboot_path):
        """Get identifier token from fastboot oem get_identifier_token output."""
        rc, out, err = self._run(
            [fastboot_path, '-s', self.device_sn, 'oem', 'get_identifier_token'],
            timeout=30
        )
        combined = (out + err).strip()

        # 原始输出始终记录，便于和手动命令的结果核对
        self._log(f"[DEBUG] token 原始输出:\n{combined or '(无输出)'}")

        if rc != 0:
            self._log(f"[ERROR] 获取 identifier token 失败（fastboot 返回 {rc}）",
                      is_error=True)
            if re.search(r'unknown command|not supported|unrecognized',
                         combined, re.IGNORECASE):
                self._log("[提示] 该 bootloader 不支持 oem get_identifier_token，"
                          "设备可能不是展讯平台，请改用 MTK 解锁方式", is_error=True)
            return None

        parts = []
        for line in combined.split('\n'):
            line = line.strip().replace('\r', '')
            if not line:
                continue
            if re.match(r'^(OKAY|FAILED|FINISHED)\b', line, re.IGNORECASE):
                continue
            line = re.sub(r'^\(bootloader\)\s*', '', line)
            line = re.sub(r'^Identifier token:\s*', '', line, flags=re.IGNORECASE)
            compact = re.sub(r'\s+', '', line)
            # 只接受纯十六进制行，避免把报错文本里的 a-f 当成 token
            if compact and re.fullmatch(r'[0-9a-fA-F]+', compact):
                parts.append(compact)

        token = ''.join(parts)
        self._log(f"解析到 token 长度: {len(token)}")

        if len(token) < 10:
            self._log("[ERROR] 未解析到有效的 identifier token，中止解锁", is_error=True)
            return None
        if len(token) % 2 != 0:
            self._log(f"[ERROR] token 不是偶数个十六进制字符，中止解锁: {token}",
                      is_error=True)
            return None

        self._log(f"解析到 token: {token}")
        return token

    def _sign_token(self, token, pem, sign_bin):
        """Sign the identifier token with the pem, via the bundled script first.

        `signidentifier_unlockbootloader.sh` is one of the documented 展讯解锁
        commands, so it is executed (and its command line logged) whenever
        bash is available. Only when bash/script is missing or fails does the
        tool fall back to the in-process equivalent signing.
        """
        script = os.path.join(_get_unlock_dir(), 'signidentifier_unlockbootloader.sh')
        if os.path.isfile(script) and shutil.which('bash'):
            # 脚本会在当前目录写 identifier/padding 临时文件，用独立目录
            # 避免多台设备同时签名时互相覆盖
            work_dir = tempfile.mkdtemp(prefix='spd_sign_')
            try:
                rc, out, err = self._run(
                    ['bash', script, token, pem, sign_bin],
                    timeout=60, cwd=work_dir)
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            for line in (out + err).strip().splitlines():
                if re.search(r'records (in|out)$|bytes copied,', line):
                    continue
                self._log(line)
            if rc == 0 and os.path.isfile(sign_bin) and os.path.getsize(sign_bin) > 0:
                return
            self._log(f"[WARNING] 签名脚本未生成有效的签名文件（返回 {rc}），"
                      "改用内置签名", is_error=True)
        else:
            self._log("[INFO] 未找到 bash 或 signidentifier_unlockbootloader.sh，使用内置签名")
        _sign_identifier_token(token, pem, sign_bin)

    def _reboot_to(self, fastboot, target):
        """Reboot to target mode using the command that matches the current mode
        (adb state 'device' -> adb reboot; fastboot state 'fastboot' -> fastboot reboot)."""
        mode, serial = self._detect_mode(fastboot)
        if mode == 'fastboot':
            self._log(f"设备处于 fastboot 模式，使用 fastboot reboot {target}")
            rc, out, err = self._run(
                [fastboot, '-s', serial, 'reboot', target], timeout=30
            )
        elif mode == 'adb':
            self._log(f"设备处于 ADB 模式，使用 adb reboot {target}")
            rc, out, err = self._run(
                [self.adb_path, '-s', self.device_sn, 'reboot', target], timeout=30
            )
        else:
            self._log("[ERROR] 未检测到设备 (ADB/fastboot)，无法重启", is_error=True)
            return
        if rc != 0 and err:
            self._log(f"[WARNING] reboot {target}: {err.strip()}")

    def _check_fastboot_device(self, fastboot):
        """Check if device is currently in fastboot mode."""
        rc, out, err = self._run([fastboot, 'devices'], timeout=10)
        for line in out.strip().split('\n'):
            if line.strip() and self.device_sn in line:
                return True
        return False

    def _check_device_unlocked(self, fastboot, platform=None, quiet=False,
                               unknown_is_unlocked=True):
        """Check bootloader unlock state.

        Returns True (unlocked), False (locked) or None (cannot determine).
        `platform` is 'mtk' or 'spd' when known. On MTK, `getvar secure`
        returns `secure: yes` EVEN WHEN UNLOCKED, so it must never be used
        as a lock indicator there; only explicit `unlocked: yes/no` counts.
        """
        def log(msg, is_error=False):
            if not quiet:
                self._log(msg, is_error)

        rc, out, err = self._run(
            [fastboot, '-s', self.device_sn, 'getvar', 'unlocked'],
            timeout=10, log_cmd=not quiet
        )
        combined = out + err
        lowered = combined.lower()
        if not quiet:
            self._log(f"[DEBUG] getvar unlocked 返回: {lowered.strip()!r}")

        # Bootloader output observed while finishing the MTK unlock flow.
        if re.search(r'unlock auth ok', lowered):
            log("设备已解锁 ✓")
            return True

        # Positive indicators: device IS unlocked
        if re.search(r'\bunlocked:\s*yes\b', lowered):
            log("设备已解锁 ✓")
            return True

        # Negative indicators: device IS locked
        if re.search(r'\bunlocked:\s*no\b', lowered):
            log("设备未解锁 ✗ — bootloader 处于锁定状态")
            return False

        # MTK bootloaders leave `unlocked` empty and report secure:yes even
        # after a successful unlock — do not fall through to the secure check.
        if platform == 'mtk':
            log("[INFO] MTK 设备暂未返回 unlocked 状态（可能正在重启），继续确认...")
            return None

        # Some SPD devices use 'secure' variable: secure:no = unlocked
        rc2, out2, err2 = self._run(
            [fastboot, '-s', self.device_sn, 'getvar', 'secure'],
            timeout=10, log_cmd=not quiet
        )
        combined2 = out2 + err2
        lowered2 = combined2.lower()
        if not quiet:
            self._log(f"[DEBUG] getvar secure 返回: {lowered2.strip()!r}")
        if re.search(r'\bsecure:\s*no\b', lowered2):
            log("设备已解锁 (via getvar secure) ✓")
            return True
        if re.search(r'\bsecure:\s*yes\b', lowered2):
            if platform == 'spd':
                log("设备未解锁 ✗ — bootloader 处于锁定状态 (via getvar secure)")
                return False
            # Unknown platform (e.g. flash pre-check): secure:yes is not a
            # reliable lock indicator — MTK reports it while unlocked.
            log("[WARNING] 无法确定解锁状态 (secure:yes 在 MTK 上并不代表锁定)")
            return None

        # --- 展讯(SPD)平台兼容检测 ---
        # SPD fastboot 的 unlocked/secure 变量存在但值经常为空，
        # 且 oem device-info / getvar all 也不可用。
        # 请肉眼确认手机屏幕显示，解锁成功时 bootloader 界面会显示 info: unlock
        if platform == 'spd':
            if unknown_is_unlocked:
                log("[INFO] 展讯设备 fastboot 无法查询解锁状态")
                log("[INFO] ★★★ 请肉眼确认手机屏幕 ★★★")
                log("[INFO] 解锁成功时 bootloader 界面会显示 info: unlock")
                log("[INFO] 确认已解锁则忽略此提示，继续执行")
                return True
            # Pre-check before unlocking: never assume unlocked when unknown.
            log("[INFO] 展讯设备 fastboot 无法查询解锁状态，继续执行解锁")
            return None
        return None

    def run_flash_system(self, img_path):
        """Flash system image (MTK & Spreadtrum).
        Steps: reboot fastboot -> delete/create logical partition -> erase userdata -> flash system_a"""
        self._open_log()
        try:
            fastboot = _get_fastboot_path()
            if not fastboot:
                self._done(False, "未找到 fastboot 工具")
                return

            self._log("=== 刷入 system 镜像 ===")
            self._log(f"镜像: {img_path}")

            self._log("步骤 1/5: 重启到 fastbootd 模式...")
            self._reboot_to(fastboot, 'fastboot')

            self._log("步骤 2/5: 等待 fastboot 设备...")
            if not self._wait_fastboot_device(120):
                self._done(False, "等待 fastboot 设备超时")
                return

            unlock_state = self._check_device_unlocked(fastboot)
            if unlock_state is False:
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return
            if unlock_state is None:
                self._log("[WARNING] 无法确定 bootloader 解锁状态，继续执行；"
                          "若设备已锁定，后续命令会失败")

            self._log("步骤 3/5: 重建 product_a 逻辑分区...")
            rc, out, err = self._run(
                [fastboot, '-s', self.device_sn, 'delete-logical-partition', 'product_a'],
                timeout=30
            )
            out_err = (out + err).lower()
            self._log(out.strip() if out.strip() else (err.strip() if err else "delete-logical-partition product_a 完成"))
            if re.search(r'(?<!un)locked', out_err):
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return

            rc, out, err = self._run(
                [fastboot, '-s', self.device_sn, 'create-logical-partition', 'product_a', '0'],
                timeout=30
            )
            out_err = (out + err).lower()
            self._log(out.strip() if out.strip() else (err.strip() if err else "create-logical-partition product_a 0 完成"))
            if re.search(r'(?<!un)locked', out_err):
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return

            self._log("步骤 4/5: 清除 userdata...")
            rc, out, err = self._run(
                [fastboot, '-s', self.device_sn, 'erase', 'userdata'],
                timeout=60
            )
            out_err = (out + err).lower()
            self._log(out.strip() if out.strip() else (err.strip() if err else "erase userdata 完成"))
            if re.search(r'(?<!un)locked', out_err):
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return
            if rc != 0:
                self._log(f"[WARNING] erase userdata 返回非零: {err.strip() if err else out.strip()}")

            self._log("步骤 5/5: 刷入 system_a 镜像...")
            rc, out, err = self._run(
                [fastboot, '-s', self.device_sn, 'flash', 'system_a', img_path],
                timeout=600
            )
            out_err = (out + err).lower()
            self._log_clean(out.strip() or err.strip())
            if re.search(r'(?<!un)locked', out_err):
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return
            if rc != 0:
                self._log(f"[WARNING] flash system_a 返回非零: {err.strip() if err else ''}")
                self._done(False, "system 镜像刷入失败")
                return

            self._done(True, "system 镜像刷入完成")
        except Exception as e:
            self._done(False, f"刷入 system 异常: {e}")

    def run_flash_vendor_boot(self, img_path):
        """Flash vendor_boot image (MTK & Spreadtrum).
        Steps: reboot bootloader -> check unlock -> erase userdata -> flash vendor_boot_a"""
        self._open_log()
        try:
            fastboot = _get_fastboot_path()
            if not fastboot:
                self._done(False, "未找到 fastboot 工具")
                return

            self._log("=== 刷入 vendor_boot 镜像 ===")
            self._log(f"镜像: {img_path}")

            self._log("步骤 1/4: 重启到 bootloader 模式...")
            self._reboot_to(fastboot, 'bootloader')

            self._log("步骤 2/4: 等待 fastboot 设备...")
            if not self._wait_fastboot_device(120):
                self._done(False, "等待 fastboot 设备超时")
                return

            unlock_state = self._check_device_unlocked(fastboot)
            if unlock_state is False:
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return
            if unlock_state is None:
                self._log("[WARNING] 无法确定 bootloader 解锁状态，继续执行；"
                          "若设备已锁定，后续命令会失败")

            self._log("步骤 3/4: 清除 userdata...")
            rc, out, err = self._run(
                [fastboot, '-s', self.device_sn, 'erase', 'userdata'],
                timeout=60
            )
            out_err = (out + err).lower()
            self._log(out.strip() if out.strip() else (err.strip() if err else "erase userdata 完成"))
            if re.search(r'(?<!un)locked', out_err):
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return
            if rc != 0:
                self._log(f"[WARNING] erase userdata 返回非零: {err.strip() if err else out.strip()}")

            self._log("步骤 4/4: 刷入 vendor_boot_a 镜像...")
            rc, out, err = self._run(
                [fastboot, '-s', self.device_sn, 'flash', 'vendor_boot_a', img_path],
                timeout=120
            )
            out_err = (out + err).lower()
            self._log_clean(out.strip() or err.strip())
            if re.search(r'(?<!un)locked', out_err):
                self._done(False, "设备 bootloader 未解锁，请先执行解锁操作后再刷入镜像")
                return
            if rc != 0:
                self._log(f"[WARNING] flash vendor_boot_a 返回非零: {err.strip() if err else ''}")
                self._done(False, "vendor_boot 镜像刷入失败")
                return

            self._done(True, "vendor_boot 镜像刷入完成")
        except Exception as e:
            self._done(False, f"刷入 vendor_boot 异常: {e}")

    def _done(self, success, message):
        if self._unlock_gate is not None:
            # This device stopped without sending an unlock command (or has
            # already sent it); either way it no longer gates later waves.
            self._unlock_gate.abandon(self._unlock_index)
        if not self._cancelled:
            self._log(f"=== {'成功' if success else '失败'}: {message} ===")
            self.signals.finished.emit(self.device_sn, success, message)
        self._write_to_file(f"\n结束时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        self._write_to_file(f"日志文件: {self._log_path}" if self._log_path else "")
        self._close_log()
