import os
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel
from PyQt6.QtCore import Qt, QTimer

from ..html_reader import HtmlReader


class EnvironmentSetup(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._loaded = False
        self._html_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            'html', 'XTS测试环境配置---胡光银.html')
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._placeholder = self._create_loading()
        layout.addWidget(self._placeholder)

    def _create_loading(self):
        widget = QWidget()
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        layout = QVBoxLayout(widget)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint = QLabel("正在加载页面...")
        hint.setStyleSheet("color: rgba(255,255,255,0.8); font-size: 16px;")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)
        return widget

    def showEvent(self, event):
        if not self._loaded:
            self._loaded = True
            # 延迟到下一轮事件循环再构建阅读器，避免点击菜单瞬间阻塞 UI
            QTimer.singleShot(0, self._init_reader)
        super().showEvent(event)

    def _init_reader(self):
        if not self.isVisible():
            # 加载完成前已切走，下次显示时再加载
            self._loaded = False
            return
        reader = HtmlReader(self._html_path)
        layout = self.layout()
        if layout:
            layout.replaceWidget(self._placeholder, reader)
            self._placeholder.deleteLater()
            self._placeholder = reader
            reader.show()
