from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QListWidget, QListWidgetItem, QAbstractItemView, QLabel,
    QSizePolicy, QTextEdit
)
from PyQt6.QtCore import Qt, QTimer, QEvent
from PyQt6.QtGui import QPainter, QBrush, QColor, QPen

from .utils import _get_fastboot_path, _run_command


class ElidedButton(QPushButton):
    """Button that shortens its text with an ellipsis when space runs out.

    A small explicit minimum size lets two buttons split their row 50/50
    instead of being held apart by their text widths; the full text stays
    available in the tooltip.
    """

    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self._full_text = text
        self.setToolTip(text)
        self.setMinimumSize(10, 28)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        available = self.width() - 16   # leave room for border + padding
        if available <= 0:
            return
        # 中间省略：保留序列号首尾，便于区分多台设备
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideMiddle, available)
        if elided != self.text():
            self.setText(elided)


class LogView(QTextEdit):
    """Log display with a header row on top and action buttons at the bottom.

    Both are docked inside the frame via viewport margins, so log text
    scrolls between them instead of being covered.
    """

    _SIDE_PADDING = 6

    def __init__(self, parent=None):
        super().__init__(parent)
        self._header = None
        self._header_height = 0
        self._overlay = None
        self._button_height = 28
        self._overlay_height = 0
        self.viewport().installEventFilter(self)

    def set_header_widget(self, widget, height=28):
        """Dock `widget` in a strip at the top edge, inside the frame."""
        self._header = widget
        self._header_height = height
        widget.setParent(self)
        self._apply_viewport_margins()
        self._place_children()
        widget.show()
        widget.raise_()

    def set_overlay_widget(self, widget, button_height=28, padding=6):
        """Dock `widget` in a strip at the bottom edge, inside the frame."""
        self._overlay = widget
        self._button_height = button_height
        self._overlay_height = button_height + 2 * padding
        widget.setParent(self)
        self._apply_viewport_margins()
        self._place_children()
        widget.show()
        widget.raise_()

    def _apply_viewport_margins(self):
        self.setViewportMargins(0, self._header_height, 0, self._overlay_height)

    def _place_children(self):
        vg = self.viewport().geometry()
        if self._header is not None:
            self._header.setGeometry(vg.left(), vg.top() - self._header_height,
                                     vg.width(), self._header_height)
        if self._overlay is not None:
            width = max(0, vg.width() - 2 * self._SIDE_PADDING)
            y = vg.bottom() + 1 + self._SIDE_PADDING
            self._overlay.setGeometry(vg.left() + self._SIDE_PADDING, y,
                                      width, self._button_height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_children()

    def eventFilter(self, obj, event):
        if obj is self.viewport() and event.type() == QEvent.Type.Resize:
            self._place_children()
        return super().eventFilter(obj, event)


class DeviceListPopup(QWidget):
    """Popup for selecting up to 4 devices."""

    def __init__(self, parent, all_devices, selected_devices, on_selection_changed):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self._tip_label = QLabel("⚡ 最多可同时选择 4 台设备 (实时生效)")
        self._tip_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tip_label.setStyleSheet("color: #666; font-size: 12px; padding: 2px;")
        layout.addWidget(self._tip_label)

        self._list_widget = QListWidget()
        self._list_widget.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self._list_widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list_widget.setStyleSheet("""
            QListWidget {
                background-color: transparent;
                border: none;
                outline: none;
            }
            QListWidget::item {
                padding: 6px 12px;
                min-height: 30px;
                color: #333;
            }
            QListWidget::item:selected {
                background-color: rgba(224, 224, 224, 0.7);
            }
            QListWidget::item:hover {
                background-color: rgba(224, 224, 224, 0.7);
            }
        """)

        self._last_valid = list(selected_devices)
        self._on_selection_changed = on_selection_changed

        for device in all_devices:
            item = QListWidgetItem(device)
            self._list_widget.addItem(item)
            if device in selected_devices:
                item.setSelected(True)

        self._list_widget.itemSelectionChanged.connect(self._handle_selection)
        layout.addWidget(self._list_widget)

        item_height = self._list_widget.sizeHintForRow(0) if self._list_widget.count() > 0 else 30
        visible_items = min(self._list_widget.count(), 5)
        self._list_widget.setFixedHeight(item_height * visible_items + 4)
        self.setMaximumHeight(400)

    def _handle_selection(self):
        selected = [item.text() for item in self._list_widget.selectedItems()]
        if len(selected) > 4:
            for i in range(self._list_widget.count()):
                item = self._list_widget.item(i)
                item.setSelected(item.text() in self._last_valid)
            self._tip_label.setText("⚠️ 最多只能选择 4 台设备！")
            self._tip_label.setStyleSheet("color: red; font-size: 12px; padding: 2px;")
            QTimer.singleShot(1500, lambda: (
                self._tip_label.setText("⚡ 最多可同时选择 4 台设备 (实时生效)"),
                self._tip_label.setStyleSheet("color: #666; font-size: 12px; padding: 2px;")
            ))
        else:
            self._last_valid = list(selected)
            self._on_selection_changed(selected)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setBrush(QBrush(QColor(255, 255, 255, 178)))
        painter.setPen(QPen(QColor(0, 0, 0, 80), 1))
        painter.drawRect(self.rect())


def build_device_panels(container_layout, selected_devices, device_logs, device_log_buffers,
                        get_button_style, reboot_callback, resend_unlock_callback,
                        resend_buttons, resend_ready_sns, adb_path_func):
    """Build per-device log panels with reboot / resend-unlock buttons.

    Returns updated device_logs dict.
    """
    device_logs.clear()
    while container_layout.count():
        item = container_layout.takeAt(0)
        if item.widget():
            item.widget().deleteLater()

    fastboot = _get_fastboot_path()

    for device_sn in selected_devices:
        wrapper = QVBoxLayout()
        wrapper.setContentsMargins(0, 0, 0, 0)
        wrapper.setSpacing(4)

        text_edit = LogView()
        text_edit.setReadOnly(True)
        text_edit.setPlaceholderText("日志输出...")
        text_edit.setStyleSheet("""
            QTextEdit {
                background-color: rgba(255, 255, 255, 0.7);
                border: 1px solid #4A90D9;
                color: #333;
                font-size: 12px;
                border-radius: 0px;
            }
        """)
        text_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        wrapper.addWidget(text_edit, 1)
        device_logs[device_sn] = text_edit

        sn_label = QLabel(f"SN: {device_sn}")
        sn_label.setToolTip(device_sn)
        # 与下方「重启」按钮同款样式（蓝底白字、同边框/字号），仅文字左对齐
        sn_label.setStyleSheet("""
            QLabel {
                background-color: #4A90D9;
                border: 1px solid #bdc3c7;
                border-radius: 0px;
                color: white;
                font-size: 14px;
                padding: 0px 8px;
            }
        """)
        text_edit.set_header_widget(sn_label)

        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(6)

        reboot_btn = ElidedButton("重启")
        reboot_btn.setFixedHeight(28)
        reboot_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        reboot_btn.setStyleSheet(get_button_style())
        reboot_btn.setToolTip(f"重启设备 {device_sn}")
        reboot_btn.clicked.connect(lambda checked, sn=device_sn: reboot_callback(sn, fastboot, adb_path_func()))
        button_row.addWidget(reboot_btn, 1)

        resend_btn = ElidedButton("解锁")
        resend_btn.setFixedHeight(28)
        resend_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        resend_btn.setEnabled(device_sn in resend_ready_sns)
        resend_btn.setStyleSheet(get_button_style())
        resend_btn.setToolTip(
            f"重新发送解锁命令到 {device_sn}\n"
            "自动使用该设备最近一次执行的 MTK/展讯 解锁命令\n"
            "（解锁失败后可用；设备需处于 bootloader/fastboot 模式）")
        resend_btn.clicked.connect(
            lambda checked, sn=device_sn: resend_unlock_callback(sn))
        button_row.addWidget(resend_btn, 1)
        resend_buttons[device_sn] = resend_btn

        overlay = QWidget()
        overlay.setLayout(button_row)
        text_edit.set_overlay_widget(overlay)

        wrap_widget = QWidget()
        wrap_widget.setLayout(wrapper)
        container_layout.addWidget(wrap_widget)

        if device_sn in device_log_buffers:
            for msg in device_log_buffers[device_sn]:
                text_edit.append(msg)
            del device_log_buffers[device_sn]

    return device_logs


def get_adb_devices(adb_path):
    """Get devices currently in ADB mode as {serial: state} (`device`, `recovery`, ...)."""
    if not adb_path:
        return {}
    try:
        rc, out, err = _run_command([adb_path, 'devices'], timeout=10)
        if rc != 0:
            return {}
        devices = {}
        for line in out.strip().split('\n'):
            parts = line.split()
            if len(parts) >= 2 and parts[1] != 'offline':
                devices[parts[0]] = parts[1]
        return devices
    except Exception:
        return {}


def get_fastboot_devices():
    """Get devices currently in fastboot mode."""
    fastboot = _get_fastboot_path()
    if not fastboot:
        return []
    try:
        rc, out, err = _run_command([fastboot, 'devices'], timeout=10)
        if rc != 0:
            return []
        devices = []
        for line in out.strip().split('\n'):
            line = line.strip()
            if line and '\t' in line:
                sn = line.split('\t')[0].strip()
                if sn:
                    devices.append(sn)
        return devices
    except Exception:
        return []
