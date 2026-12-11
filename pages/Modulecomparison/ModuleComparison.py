from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QMessageBox, QApplication
from PyQt6.QtCore import Qt, QThread, pyqtSignal
import os

# 导入各个模块
from .ui_components import (create_file_selection_combo, create_file_selection_button,
                           create_action_button, create_display_textedit,
                           create_command_textedit, get_combo_box_style, get_text_edit_style)
from .button_manager import ButtonManager
from .file_dialog_manager import FileDialogManager
from .comparison_engine import ComparisonEngine
from .fail_extractor import (extract_fails, format_fail_list, format_fail_items,
                             compare_fail_reports, build_verdict_text,
                             build_fail_include_filter_commands)

class FailExtractionThread(QThread):
    """后台线程：提取新旧文件的 FAIL 项。

    大报告（约 1GB）解析需要十几秒，放在后台线程避免卡死界面。
    """

    progress = pyqtSignal(int, str)             # (0=旧文件/1=新文件, 提示文本)
    finished_extraction = pyqtSignal(object, object, object, object)
    # (old_report, old_error, new_report, new_error)

    def __init__(self, old_file_path, new_file_path, parent=None):
        super().__init__(parent)
        self.old_file_path = old_file_path
        self.new_file_path = new_file_path

    def run(self):
        try:
            self.progress.emit(
                0, f"正在解析旧文件（大文件约需十余秒），请稍候...\n{self.old_file_path}")
            old_report, old_error = extract_fails(self.old_file_path)

            new_report = new_error = None
            if old_report is not None:
                self.progress.emit(
                    1, f"正在解析新文件（大文件约需十余秒），请稍候...\n{self.new_file_path}")
                new_report, new_error = extract_fails(self.new_file_path)

            self.finished_extraction.emit(old_report, old_error, new_report, new_error)
        except Exception as exc:
            # 保证异常时也通知界面恢复按钮/光标，而不是一直卡在禁用状态
            self.finished_extraction.emit(None, f"提取失败: {exc}", None, None)


class ComparisonThread(QThread):
    """后台线程：执行模块对比，避免大文件解析卡死界面"""

    finished_comparison = pyqtSignal(object)  # comparison_result 或 None

    def __init__(self, comparison_engine, old_file_path, new_file_path, parent=None):
        super().__init__(parent)
        self.comparison_engine = comparison_engine
        self.old_file_path = old_file_path
        self.new_file_path = new_file_path

    def run(self):
        try:
            result = self.comparison_engine.perform_comparison(
                self.old_file_path, self.new_file_path)
        except Exception:
            result = None
        self.finished_comparison.emit(result)


class Modulecomparison(QWidget):
    """对比模块页面"""

    def __init__(self):
        super().__init__()
        self.button_manager = ButtonManager()
        self.file_dialog_manager = FileDialogManager(self)
        self.comparison_engine = ComparisonEngine()
        self._fail_thread = None
        self._fail_previous_texts = ("", "")
        self._compare_thread = None
        self._compare_previous_texts = ("", "")
        self.setup_ui()

        # 退出时等待后台线程结束，避免 QThread 运行中被销毁
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._wait_background_threads)

    def _wait_background_threads(self):
        """程序退出前等待后台线程结束"""
        for thread in (self._fail_thread, self._compare_thread):
            if thread is not None and thread.isRunning():
                thread.wait(5000)
    
    def setup_ui(self):
        """设置UI界面"""
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(6, 6, 6, 6)
        
        # 创建UI组件
        self.create_file_selection_ui(layout)
        self.create_action_buttons_ui(layout)
        self.create_display_areas_ui(layout)
        self.create_abi_display_areas_ui(layout)
        self.create_command_areas_ui(layout)
        
        # 连接按钮事件
        self.connect_button_events()
        
        # 初始状态更新 - 两个按钮都设为蓝色
        self.set_initial_button_styles()
    
    def create_file_selection_ui(self, layout):
        """创建文件选择UI"""
        # 旧文件选择
        old_file_layout = QHBoxLayout()
        self.old_file_combo_box = create_file_selection_combo("选择旧文件/目前支持xml,html,txt格式")
        self.select_old_file_btn = create_file_selection_button("选择旧文件")
        old_file_layout.addWidget(self.old_file_combo_box, 1)
        old_file_layout.addWidget(self.select_old_file_btn)
        layout.addLayout(old_file_layout)
        
        # 新文件选择
        new_file_layout = QHBoxLayout()
        self.new_file_combo_box = create_file_selection_combo("选择新文件/目前支持xml,html,txt格式")
        self.select_new_file_btn = create_file_selection_button("选择新文件")
        new_file_layout.addWidget(self.new_file_combo_box, 1)
        new_file_layout.addWidget(self.select_new_file_btn)
        layout.addLayout(new_file_layout)
    
    def create_action_buttons_ui(self, layout):
        """创建操作按钮UI - 各占三分之一宽度，高度36"""
        action_layout = QHBoxLayout()
        self.start_compare_btn = create_action_button("开始对比")
        self.extract_fail_btn = create_action_button("提取fail项")
        self.clear_log_btn = create_action_button("清除记录")
        action_layout.addWidget(self.start_compare_btn, 1)
        action_layout.addWidget(self.extract_fail_btn, 1)
        action_layout.addWidget(self.clear_log_btn, 1)
        layout.addLayout(action_layout)
    
    def create_display_areas_ui(self, layout):
        """创建显示区域UI"""
        display_layout = QHBoxLayout()
        self.left_display = create_display_textedit("旧文件独有模块将显示在这里")
        self.right_display = create_display_textedit("新文件独有模块将显示在这里")
        display_layout.addWidget(self.left_display, 1)
        display_layout.addWidget(self.right_display, 1)
        layout.addLayout(display_layout, 3)

    def create_abi_display_areas_ui(self, layout):
        """创建独有架构模块显示区域UI"""
        abi_layout = QHBoxLayout()
        self.left_abi_display = create_display_textedit("旧文件独有架构模块将显示在这里（不计入--include-filter）")
        self.right_abi_display = create_display_textedit("新文件独有架构模块将显示在这里（不计入--include-filter）")
        abi_layout.addWidget(self.left_abi_display, 1)
        abi_layout.addWidget(self.right_abi_display, 1)
        layout.addLayout(abi_layout, 1)
    
    def create_command_areas_ui(self, layout):
        """创建命令区域UI"""
        command_layout = QHBoxLayout()
        
        left_command_layout = QVBoxLayout()
        self.left_import_display = create_command_textedit("旧文件独有的模块引入命令将显示在这里")
        left_command_layout.addWidget(self.left_import_display)
        
        right_command_layout = QVBoxLayout()
        self.right_import_display = create_command_textedit("新文件独有的模块引入命令将显示在这里")
        right_command_layout.addWidget(self.right_import_display)
        
        command_layout.addLayout(left_command_layout, 1)
        command_layout.addLayout(right_command_layout, 1)
        layout.addLayout(command_layout, 2)
    
    def connect_button_events(self):
        """连接按钮事件"""
        self.select_old_file_btn.clicked.connect(
            lambda: self.on_file_select_button_clicked('select_old_file', 
                self.old_file_combo_box, "选择旧文件"))
        
        self.select_new_file_btn.clicked.connect(
            lambda: self.on_file_select_button_clicked('select_new_file', 
                self.new_file_combo_box, "选择新文件"))
        
        # 操作按钮保持原有功能，不改变样式
        self.start_compare_btn.clicked.connect(self.start_comparison)
        self.extract_fail_btn.clicked.connect(self.extract_fail_items)
        self.clear_log_btn.clicked.connect(self.on_clear_log_clicked)
    
    def on_file_select_button_clicked(self, button_type, combo_box, dialog_title):
        """处理文件选择按钮点击事件"""
        # 先执行文件选择
        file_selected = self.file_dialog_manager.open_file_dialog(combo_box, dialog_title)
        
        # 只有成功选择了文件，才更新按钮和文件选择框的样式
        if file_selected:
            # 切换按钮状态
            new_state = self.button_manager.toggle_button_state(button_type)
            
            # 更新按钮样式
            button = self.get_button_by_type(button_type)
            if button:
                button.setStyleSheet(self.button_manager.get_file_button_style(new_state))
            
            # 更新文件选择框样式
            combo_box.setStyleSheet(get_combo_box_style(new_state))
    
    def get_button_by_type(self, button_type):
        """根据按钮类型获取按钮对象"""
        button_map = {
            'select_old_file': self.select_old_file_btn,
            'select_new_file': self.select_new_file_btn,
            'start_compare': self.start_compare_btn,
            'extract_fail': self.extract_fail_btn,
            'clear_log': self.clear_log_btn
        }
        return button_map.get(button_type)
    
    def start_comparison(self):
        """开始对比（后台线程执行，避免大文件卡死界面）"""
        old_file_path = self.old_file_combo_box.currentText().strip()
        new_file_path = self.new_file_combo_box.currentText().strip()

        if not old_file_path or not new_file_path:
            QMessageBox.warning(self, "开始对比", "请先选择旧文件和新文件")
            return
        if not os.path.exists(old_file_path) or not os.path.exists(new_file_path):
            QMessageBox.warning(self, "开始对比", "文件不存在，请重新选择")
            return
        if self._compare_thread is not None and self._compare_thread.isRunning():
            return

        self.set_buttons_enabled(False)
        self._compare_previous_texts = (self.left_display.toPlainText(),
                                        self.right_display.toPlainText())

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.left_display.setPlainText(f"正在对比旧文件，请稍候...\n{old_file_path}")
        self.right_display.setPlainText(f"正在对比新文件，请稍候...\n{new_file_path}")

        self._compare_thread = ComparisonThread(
            self.comparison_engine, old_file_path, new_file_path, self)
        self._compare_thread.finished_comparison.connect(self.on_comparison_finished)
        self._compare_thread.finished.connect(self.on_comparison_thread_finished)
        self._compare_thread.start()

    def on_comparison_finished(self, comparison_result):
        """对比线程完成，恢复界面并显示结果"""
        QApplication.restoreOverrideCursor()
        self.set_buttons_enabled(True)

        if comparison_result is None:
            previous_left, previous_right = self._compare_previous_texts
            self.left_display.setPlainText(previous_left)
            self.right_display.setPlainText(previous_right)
            QMessageBox.warning(self, "开始对比",
                                "对比失败：无法解析所选文件，请确认文件格式与内容")
            return

        self.update_displays(comparison_result)

    def on_comparison_thread_finished(self):
        """线程结束后清理引用"""
        if self._compare_thread is not None:
            self._compare_thread.deleteLater()
            self._compare_thread = None

    def extract_fail_items(self):
        """提取新旧文件的 FAIL 项，并对比两份 FAIL 项是否完全一致"""
        old_file_path = self.old_file_combo_box.currentText().strip()
        new_file_path = self.new_file_combo_box.currentText().strip()

        if not old_file_path or not new_file_path:
            QMessageBox.warning(self, "提取fail项",
                                "请先选择旧文件和新文件（需为 XML 格式的 test_result 报告）")
            return

        if not (old_file_path.lower().endswith('.xml') and
                new_file_path.lower().endswith('.xml')):
            QMessageBox.warning(self, "提取fail项",
                                "提取fail项仅支持 XML 格式的测试报告（如 test_result.xml）")
            return

        # 上次提取还未结束
        if self._fail_thread is not None and self._fail_thread.isRunning():
            return

        self.set_buttons_enabled(False)
        self._fail_previous_texts = (self.left_display.toPlainText(),
                                     self.right_display.toPlainText())

        # 大报告解析需要十几秒，放到后台线程，避免卡死界面
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.left_display.setPlainText("准备解析旧文件，请稍候...")
        self.right_display.setPlainText("准备解析新文件，请稍候...")

        self._fail_thread = FailExtractionThread(old_file_path, new_file_path, self)
        self._fail_thread.progress.connect(self.on_fail_extraction_progress)
        self._fail_thread.finished_extraction.connect(self.on_fail_extraction_finished)
        self._fail_thread.finished.connect(self.on_fail_thread_finished)
        self._fail_thread.start()

    def on_fail_extraction_progress(self, side, text):
        """后台解析进度提示"""
        box = self.left_display if side == 0 else self.right_display
        box.setPlainText(text)

    def on_fail_extraction_finished(self, old_report, old_error, new_report, new_error):
        """后台提取完成，恢复界面并显示结果"""
        QApplication.restoreOverrideCursor()
        self.set_buttons_enabled(True)

        error_message = None
        if old_report is None:
            error_message = f"旧文件提取失败：\n{old_error}"
        elif new_report is None:
            error_message = f"新文件提取失败：\n{new_error}"

        if error_message:
            previous_left, previous_right = self._fail_previous_texts
            self.left_display.setPlainText(previous_left)
            self.right_display.setPlainText(previous_right)
            QMessageBox.warning(self, "提取fail项", error_message)
            return

        self.update_fail_displays(old_report, new_report)

    def on_fail_thread_finished(self):
        """线程结束后清理引用"""
        if self._fail_thread is not None:
            self._fail_thread.deleteLater()
            self._fail_thread = None

    def update_fail_displays(self, old_report, new_report):
        """更新显示区域 - FAIL 项提取与对比结果"""
        comparison = compare_fail_reports(old_report, new_report)
        verdict_text = build_verdict_text(old_report, new_report, comparison)
        old_commands = build_fail_include_filter_commands(
            comparison['old_only'], comparison['old_only_aborted'])
        new_commands = build_fail_include_filter_commands(
            comparison['new_only'], comparison['new_only_aborted'])

        self.left_display.setText(format_fail_list(old_report))
        self.right_display.setText(format_fail_list(new_report))
        self.left_abi_display.setText(format_fail_items(
            comparison['old_only'], comparison['old_only_aborted']))
        self.right_abi_display.setText(format_fail_items(
            comparison['new_only'], comparison['new_only_aborted']))
        self.left_import_display.setText(
            verdict_text + "\n\n旧文件独有的 FAIL 项引入命令:\n"
            + ("\n".join(old_commands) if old_commands else "无"))
        self.right_import_display.setText(
            verdict_text + "\n\n新文件独有的 FAIL 项引入命令:\n"
            + ("\n".join(new_commands) if new_commands else "无"))

        # 更新边框颜色状态
        self.left_display.setStyleSheet(get_text_edit_style(old_report.has_fail))
        self.right_display.setStyleSheet(get_text_edit_style(new_report.has_fail))
        self.left_abi_display.setStyleSheet(get_text_edit_style(
            bool(comparison['old_only'] or comparison['old_only_aborted'])))
        self.right_abi_display.setStyleSheet(get_text_edit_style(
            bool(comparison['new_only'] or comparison['new_only_aborted'])))
        verdict_style = get_text_edit_style(comparison['identical'],
                                            is_error=not comparison['identical'])
        self.left_import_display.setStyleSheet(verdict_style)
        self.right_import_display.setStyleSheet(verdict_style)

        # 更新按钮样式 - 有内容时
        self.update_buttons_style_has_content()

    def update_displays(self, comparison_result):
        """更新显示区域"""
        old_abi_only = comparison_result.get('old_abi_only', [])
        new_abi_only = comparison_result.get('new_abi_only', [])
        old_abi_text = "\n".join(old_abi_only)
        new_abi_text = "\n".join(new_abi_only)
        if comparison_result.get('is_xml_comparison', False):
            # 更新显示内容
            self.left_display.setText("\n".join(comparison_result['old_raw']))
            self.right_display.setText("\n".join(comparison_result['new_raw']))
            self.left_abi_display.setText(old_abi_text)
            self.right_abi_display.setText(new_abi_text)

            if comparison_result.get('xml_compare_level') == 'test':
                # CTS Verifier 风格（测试项级）：include-filter 模块命令不适用，
                # 保持原有行为，显示相同的测试项
                same_modules = comparison_result.get('same_modules', [])
                same_text = self.comparison_engine.format_same_modules_text(
                    same_modules, "测试项")
                self.left_import_display.setText(same_text)
                self.right_import_display.setText(same_text)
                has_same_content = len(same_text.strip()) > 0
                left_command_content = right_command_content = has_same_content
            else:
                # 模块级：显示独有模块的引入命令
                self.left_import_display.setText(comparison_result['old_command'])
                self.right_import_display.setText(comparison_result['new_command'])
                left_command_content = comparison_result['old_command'] != "无"
                right_command_content = comparison_result['new_command'] != "无"

            # 更新边框颜色状态
            has_old_content = len(comparison_result['old_raw']) > 0
            has_new_content = len(comparison_result['new_raw']) > 0

            self.left_display.setStyleSheet(get_text_edit_style(has_old_content))
            self.right_display.setStyleSheet(get_text_edit_style(has_new_content))
            self.left_abi_display.setStyleSheet(get_text_edit_style(len(old_abi_only) > 0))
            self.right_abi_display.setStyleSheet(get_text_edit_style(len(new_abi_only) > 0))
            self.left_import_display.setStyleSheet(get_text_edit_style(left_command_content))
            self.right_import_display.setStyleSheet(get_text_edit_style(right_command_content))
        else:
            # 更新显示内容
            self.left_display.setText("\n".join(comparison_result['old_raw']))
            self.right_display.setText("\n".join(comparison_result['new_raw']))
            self.left_abi_display.setText(old_abi_text)
            self.right_abi_display.setText(new_abi_text)
            self.left_import_display.setText(comparison_result['old_command'])
            self.right_import_display.setText(comparison_result['new_command'])

            # 更新边框颜色状态
            has_old_display = len(comparison_result['old_raw']) > 0
            has_new_display = len(comparison_result['new_raw']) > 0
            has_old_command = comparison_result['old_command'] != "无"
            has_new_command = comparison_result['new_command'] != "无"

            self.left_display.setStyleSheet(get_text_edit_style(has_old_display))
            self.right_display.setStyleSheet(get_text_edit_style(has_new_display))
            self.left_abi_display.setStyleSheet(get_text_edit_style(len(old_abi_only) > 0))
            self.right_abi_display.setStyleSheet(get_text_edit_style(len(new_abi_only) > 0))
            self.left_import_display.setStyleSheet(get_text_edit_style(has_old_command))
            self.right_import_display.setStyleSheet(get_text_edit_style(has_new_command))

        # 更新按钮样式 - 有内容时
        self.update_buttons_style_has_content()
    
    def set_buttons_enabled(self, enabled):
        """设置按钮启用状态"""
        self.start_compare_btn.setEnabled(enabled)
        self.extract_fail_btn.setEnabled(enabled)
        self.clear_log_btn.setEnabled(enabled)
        self.select_old_file_btn.setEnabled(enabled)
        self.select_new_file_btn.setEnabled(enabled)
    
    def on_clear_log_clicked(self):
        """清除记录按钮点击事件"""
        self.clear_all_displays()
        # 更新按钮样式 - 无内容时
        self.update_buttons_style_no_content()
    
    def clear_all_displays(self):
        """清除所有显示区域"""
        self.left_display.clear()
        self.right_display.clear()
        self.left_abi_display.clear()
        self.right_abi_display.clear()
        self.left_import_display.clear()
        self.right_import_display.clear()

        # 重置所有信息框的边框颜色为默认蓝色
        self.left_display.setStyleSheet(get_text_edit_style(False))
        self.right_display.setStyleSheet(get_text_edit_style(False))
        self.left_abi_display.setStyleSheet(get_text_edit_style(False))
        self.right_abi_display.setStyleSheet(get_text_edit_style(False))
        self.left_import_display.setStyleSheet(get_text_edit_style(False))
        self.right_import_display.setStyleSheet(get_text_edit_style(False))
    
    def set_initial_button_styles(self):
        """设置初始按钮样式 - 两个按钮都为蓝色"""
        blue_style = """
            QPushButton {
                background-color: #4A90D9;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover { color: black; 
                background-color: #3A7BC0;
            }
            QPushButton:pressed {
                background-color: #2E6AA8;
            }
        """
        self.start_compare_btn.setStyleSheet(blue_style)
        self.extract_fail_btn.setStyleSheet(blue_style)
        self.clear_log_btn.setStyleSheet(blue_style)

    def update_buttons_style_has_content(self):
        """更新按钮样式 - 有内容时"""
        # 开始对比按钮：绿色
        self.start_compare_btn.setStyleSheet("""
            QPushButton {
                background-color: #27ae60;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover { color: black; 
                background-color: #3A7BC0;
            }
            QPushButton:pressed {
                background-color: #1e8449;
            }
        """)
        
        # 提取fail项按钮：蓝色
        self.extract_fail_btn.setStyleSheet("""
            QPushButton {
                background-color: #4A90D9;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover { color: black;
                background-color: #3A7BC0;
            }
            QPushButton:pressed {
                background-color: #2E6AA8;
            }
        """)

        # 清除记录按钮：蓝色
        self.clear_log_btn.setStyleSheet("""
            QPushButton {
                background-color: #4A90D9;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover { color: black;
                background-color: #3A7BC0;
            }
            QPushButton:pressed {
                background-color: #2E6AA8;
            }
        """)

    def update_buttons_style_no_content(self):
        """更新按钮样式 - 无内容时"""
        # 开始对比按钮：蓝色
        self.start_compare_btn.setStyleSheet("""
            QPushButton {
                background-color: #4A90D9;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover { color: black; 
                background-color: #3A7BC0;
            }
            QPushButton:pressed {
                background-color: #2E6AA8;
            }
        """)
        
        # 提取fail项按钮：蓝色
        self.extract_fail_btn.setStyleSheet("""
            QPushButton {
                background-color: #4A90D9;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover { color: black;
                background-color: #3A7BC0;
            }
            QPushButton:pressed {
                background-color: #2E6AA8;
            }
        """)

        # 清除记录按钮：绿色
        self.clear_log_btn.setStyleSheet("""
            QPushButton {
                background-color: #27ae60;
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton:hover { color: black;
                background-color: #3A7BC0;
            }
            QPushButton:pressed {
                background-color: #1e8449;
            }
        """)