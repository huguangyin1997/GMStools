import sys
import os
import ctypes
import traceback


def _configure_stdio():
    """Windows 下 stdout/stderr 可能使用 cp1252 等本地编码（尤其在输出被重定向时），
    打印中文会抛 UnicodeEncodeError。统一改为 UTF-8，无法编码的字符用占位符替代。
    窗口模式下 stdout 可能为 None 或无 reconfigure 方法，跳过即可。"""
    for name in ('stdout', 'stderr'):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass


_configure_stdio()

from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtGui import QFont, QIcon, QPixmap
from PyQt6.QtCore import QSharedMemory, QSettings, QObject, QEvent, Qt, QTimer
from window_manager import WindowManager
from usekey import verify_disclaimer_accepted

class AppController(QObject):  # 继承 QObject 以使用事件过滤器
    def __init__(self):
        super().__init__()
        self.app = None
        self.window = None
        self.shared_memory = None

    def resource_path(self, relative_path):
        if hasattr(sys, '_MEIPASS'):
            return os.path.join(sys._MEIPASS, relative_path)
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)

    def get_app_dir(self):
        if getattr(sys, 'frozen', False):
            return os.path.dirname(sys.executable)
        else:
            return os.path.dirname(os.path.abspath(__file__))

    def _ensure_desktop_file(self):
        """确保 ~/.local/share/applications/GMStools.desktop 存在。
        Linux/Wayland 合成器通过 .desktop 文件确定任务栏图标，
        没有它则 setWindowIcon() 可能无效。"""
        try:
            desktop_dir = os.path.join(os.path.expanduser('~'), '.local', 'share', 'applications')
            desktop_file = os.path.join(desktop_dir, 'GMStools.desktop')

            # 找到或生成图标文件（.desktop Icon 必须是实际存在的文件）
            icon_path = None
            for name in ['app.png', 'app.ico']:
                p = self.resource_path(name)
                if os.path.exists(p):
                    icon_path = os.path.abspath(p)
                    break
            # 如果 PNG 不存在，从 app_miku.jpg 自动生成
            if not icon_path:
                for src in ['app_miku.jpg', 'Miku.jpg']:
                    src_path = self.resource_path(src)
                    if os.path.exists(src_path):
                        try:
                            from PIL import Image
                            png_path = self.resource_path('app.png')
                            Image.open(src_path).save(png_path, 'PNG')
                            icon_path = os.path.abspath(png_path)
                            print(f"✓ 已从 {src} 生成 {icon_path}")
                        except Exception:
                            pass
                        break
            if not icon_path:
                return

            os.makedirs(desktop_dir, exist_ok=True)
            exec_path = sys.executable if not getattr(sys, 'frozen', False) else os.path.abspath(sys.executable)
            work_dir = self.get_app_dir()

            content = f"""[Desktop Entry]
Type=Application
Name=GMStools
Comment=Android ADB Tools - GMS Testing
Exec={exec_path}
Path={work_dir}
Icon=GMStools
Terminal=false
Categories=Utility;Development;
StartupNotify=true
StartupWMClass=gmstools
X-GNOME-WMClass=gmstools
"""
            # 只在内容变化时才写入，避免不必要的时间戳更新
            old_content = None
            if os.path.exists(desktop_file):
                with open(desktop_file, 'r', encoding='utf-8') as f:
                    old_content = f.read()

            if old_content != content:
                with open(desktop_file, 'w', encoding='utf-8') as f:
                    f.write(content)
                print(f"✓ 已创建/更新桌面文件: {desktop_file}")
                # 仅首次：安装多尺寸图标到 XDG 路径
                try:
                    from PIL import Image
                    icons_base = os.path.join(os.path.expanduser('~'), '.local', 'share', 'icons', 'hicolor')
                    sizes = [16, 22, 24, 32, 48, 64, 128, 256]
                    dirs = []
                    src_img = Image.open(icon_path).convert('RGBA')
                    for s in sizes:
                        d = os.path.join(icons_base, f'{s}x{s}', 'apps')
                        os.makedirs(d, exist_ok=True)
                        src_img.resize((s, s), Image.LANCZOS).save(os.path.join(d, 'GMStools.png'), 'PNG')
                        dirs.append(f'{s}x{s}/apps')
                    theme_file = os.path.join(icons_base, 'index.theme')
                    with open(theme_file, 'w') as f:
                        f.write('[Icon Theme]\nName=Hicolor\nDirectories=' + ','.join(dirs) + '\n\n')
                        for d, s in zip(dirs, sizes):
                            f.write(f'[{d}]\nSize={s}\nContext=apps\nType=Fixed\n\n')
                except Exception:
                    pass
                # 刷新桌面数据库和图标缓存
                import subprocess as _sp
                for cmd in (
                    ['update-desktop-database', desktop_dir],
                    ['gtk-update-icon-cache',
                     os.path.join(os.path.expanduser('~'), '.local', 'share', 'icons'), '-f'],
                ):
                    try:
                        _sp.run(cmd, capture_output=True, timeout=2)
                    except Exception:
                        pass
        except Exception as e:
            print(f"⚠ 创建桌面文件失败: {e}")

    def initialize_application(self):
        # Windows: 必须在 QApplication 之前设置 AppUserModelID
        if sys.platform == 'win32':
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('MyCompany.GMStools.v1')
            except Exception:
                pass

        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
        self.app = QApplication(sys.argv)
        self.app.installEventFilter(self)

        self.app.setApplicationName("GMStools")
        if hasattr(self.app, 'setDesktopFileName'):
            self.app.setDesktopFileName("GMStools")

        if sys.platform != "win32":
            self._ensure_desktop_file()

        # Windows: .ico 原生 / Linux: .png 更稳定
        icon_name = 'app.ico' if sys.platform == 'win32' else 'app.png'
        icon_path = self.resource_path(icon_name)
        if not os.path.exists(icon_path):
            icon_path = self.resource_path('app.ico' if sys.platform != 'win32' else 'app.png')
        with open(os.path.join(self.get_app_dir(), 'icon_path.log'), 'w') as _f:
            _f.write(f"base={sys._MEIPASS if hasattr(sys, '_MEIPASS') else 'cwd'}\n")
            _f.write(f"icon={icon_path} exist={os.path.exists(icon_path)}\n")
        if os.path.exists(icon_path):
            icon = QIcon(icon_path)
            if not icon.isNull():
                self._persist_app_icon = icon
                self.app.setWindowIcon(icon)
        if not self._persist_app_icon:
            for fallback in ['app_miku.jpg', 'Miku.jpg']:
                fallback_path = self.resource_path(fallback)
                if os.path.exists(fallback_path):
                    pixmap = QPixmap(fallback_path)
                    if not pixmap.isNull():
                        icon = QIcon(pixmap)
                        self._persist_app_icon = icon
                        self.app.setWindowIcon(icon)
                        break

        font = QFont()
        font.setPointSize(14)
        if sys.platform == 'win32':
            font.setFamily("Microsoft YaHei")
        # Linux 不指定 family，用系统默认字体（避免 fontconfig 回退搜索延迟）
        self.app.setFont(font)

        # 单实例检查（自动清理异常退出残留的共享内存）
        self.shared_memory = QSharedMemory("GMStools_SingleInstance")
        if self.shared_memory.attach():
            # 上一个实例可能已崩溃，尝试分离后重建
            self.shared_memory.detach()
            if self.shared_memory.create(1):
                print("已清理残留共享内存")
            else:
                # 另一个实例确实在运行
                print("程序已在运行，退出当前实例")
                sys.exit(0)
        else:
            if not self.shared_memory.create(1):
                print("警告：无法创建共享内存，多实例可能不受限制")
            else:
                print("第一个实例已创建共享内存")

        return self.app

    def eventFilter(self, obj, event):
        return super().eventFilter(obj, event)

    def create_main_window(self):
        app_dir = self.get_app_dir()
        config_path = os.path.join(app_dir, "config.ini")
        settings = QSettings(config_path, QSettings.Format.IniFormat)

        signed_value = settings.value("disclaimer_accepted", "", type=str)
        if signed_value and verify_disclaimer_accepted(signed_value):
            disclaimer_accepted = True
        else:
            disclaimer_accepted = False

        self.window = WindowManager(disclaimer_already_accepted=disclaimer_accepted, config_path=config_path)
        return self.window

    def run_application(self):
        if self.window:
            # Windows: 窗口 show 之前从 EXE 内嵌资源预置图标
            if sys.platform == 'win32' and getattr(sys, 'frozen', False):
                try:
                    import ctypes as _ct
                    hwnd = int(self.window.winId())
                    hmod = _ct.windll.kernel32.GetModuleHandleW(None)
                    hsmall = _ct.windll.user32.LoadImageW(hmod, 1, 1, 16, 16, 0)
                    hbig   = _ct.windll.user32.LoadImageW(hmod, 1, 1, 32, 32, 0)
                    if hsmall:
                        _ct.windll.user32.SendMessageW(hwnd, 0x0080, 0, hsmall)
                    if hbig:
                        _ct.windll.user32.SendMessageW(hwnd, 0x0080, 1, hbig)
                except Exception:
                    pass
            self.window.show()
            # showEvent 中已通过 restoreWindowIcon() 再次加固
            if sys.platform == 'win32':
                self.window.restoreWindowIcon()
            sys.exit(self.app.exec())

def main():
    # 双击启动时工作目录可能是 $HOME，切换到程序所在目录
    if getattr(sys, 'frozen', False):
        os.chdir(os.path.dirname(sys.executable))
    else:
        os.chdir(os.path.dirname(os.path.abspath(__file__)))

    # Windows 打包：所有 Qt 代码之前，Win32 层预注册图标
    # Chromium 预热 + FramelessWindow 会抢走第一帧，必须提前锁死
    if sys.platform == 'win32' and getattr(sys, 'frozen', False):
        try:
            import ctypes as _ct
            _ct.windll.shell32.SetCurrentProcessExplicitAppUserModelID('MyCompany.GMStools.v1')
            # 从 EXE 自身资源预加载图标（ID=1 由 PyInstaller --icon 嵌入）
            hmod = _ct.windll.kernel32.GetModuleHandleW(None)
            _ct.windll.user32.LoadImageW(hmod, 1, 1, 0, 0, 0)  # 预热图标缓存
        except Exception:
            pass

    try:
        controller = AppController()
        controller.initialize_application()
        controller.create_main_window()
        controller.run_application()
    except Exception as e:
        with open("crash.log", "w", encoding="utf-8") as f:
            traceback.print_exc(file=f)
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        QMessageBox.critical(
            None,
            "GMStools 启动失败",
            f"程序启动时发生未捕获的异常，已保存错误信息到 crash.log 文件。\n\n"
            f"错误类型：{type(e).__name__}\n"
            f"错误信息：{str(e)}\n\n"
            f"请将 crash.log 文件发送给开发者。"
        )
        sys.exit(1)


if __name__ == "__main__":
    main()