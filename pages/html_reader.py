"""轻量 HTML 阅读器：替代 QtWebEngine 在应用内显示本地帮助文档。

- 解码 html 文件（兼容经过 base64 + XOR 混淆的版本，普通 HTML 原样返回）
- 左侧目录（锚点跳转）+ 右侧正文（标题、段落、列表、链接、代码块）
- 背景透明，透出主窗口背景图；不依赖 Chromium
"""
import base64
import html as _html
import os
import re
import sys
import webbrowser

from bs4 import BeautifulSoup, NavigableString, Tag
from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                             QTextBrowser, QPushButton, QFrame)

_MONO_FONT = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"

_TOC_STYLE = """
QTextBrowser {
    background-color: rgba(245, 245, 245, 0.75);
    border: 1px solid rgba(189, 195, 199, 0.8);
    border-radius: 8px;
    padding: 8px;
    color: #2c3e50;
    font-size: 14px;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
}
QScrollBar::handle:vertical {
    background-color: rgba(128, 128, 128, 0.6);
    border-radius: 4px;
    min-height: 20px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""

_CONTENT_STYLE = """
QTextBrowser {
    background: transparent;
    border: none;
    color: #333;
    font-size: 14px;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
}
QScrollBar::handle:vertical {
    background-color: rgba(128, 128, 128, 0.6);
    border-radius: 5px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""

_OPEN_BTN_STYLE = """
QPushButton {
    background-color: #4A90D9;
    color: white;
    border: none;
    border-radius: 5px;
    padding: 5px 14px;
    font-size: 13px;
    font-weight: bold;
}
QPushButton:hover {
    background-color: #3A7BC0;
    color: black;
}
QPushButton:pressed {
    background-color: #2E6AA8;
}
"""


def decode_html(content: str) -> str:
    """解码通过 JS 混淆的 HTML（base64 分片 + 顺序重排 + XOR），普通 HTML 原样返回。"""
    try:
        arrays = {}
        for m in re.finditer(r'var\s+(\w+)=\[([^\[\]]*)\];', content):
            arrays[m.group(1)] = m.group(2)
        # 分片数组：元素为带引号的字符串
        chunk_name = next((n for n, b in arrays.items() if '"' in b), None)
        if not chunk_name:
            return content
        m_order = re.search(r'\+=' + re.escape(chunk_name) + r'\[(\w+)\[', content)
        m_keys = re.search(r'(\w+)=(\w+)\.concat\((\w+)\);', content)
        if not m_order or not m_keys:
            return content
        chunks = re.findall(r'"([^"]*)"', arrays[chunk_name])
        order = [int(x) for x in arrays[m_order.group(1)].split(',')]
        key1 = [int(x) for x in arrays[m_keys.group(2)].split(',')]
        key2 = [int(x) for x in arrays[m_keys.group(3)].split(',')]
        key = key1 + key2
        if not key:
            return content
        b64 = ''.join(chunks[i] for i in order)
        raw = base64.b64decode(b64)
        data = bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))
        decoded = data.decode('utf-8')
        if '<' in decoded and '>' in decoded:
            return decoded
    except Exception:
        pass
    return content


def load_html_file(path: str) -> str:
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        return decode_html(f.read())


def _esc(text: str) -> str:
    return _html.escape(text, quote=False)


def _code_block_html(code: str) -> str:
    return (
        '<pre style="font-family: ' + _MONO_FONT + '; font-size: 13px; '
        'background-color: #f4f6f8; color: #24292e; '
        'margin: 8px 0; padding: 8px; white-space: pre-wrap;">'
        + _esc(code.strip('\n')) + '</pre>'
    )


def _inline(node) -> str:
    """把 DOM 节点转换为 QTextBrowser 支持的行内 HTML 片段。"""
    if isinstance(node, NavigableString):
        return _esc(str(node))
    if not isinstance(node, Tag):
        return ""
    name = node.name
    if name in ("script", "style", "button"):
        return ""
    if name == "br":
        return "<br/>"
    inner = "".join(_inline(c) for c in node.children)
    if name in ("strong", "b"):
        return f"<b>{inner}</b>"
    if name in ("em", "i"):
        return f"<i>{inner}</i>"
    if name in ("code", "kbd", "samp"):
        return ('<span style="font-family: ' + _MONO_FONT + '; '
                'background-color: #eceff3; color: #c7254e;">' + inner + '</span>')
    if name == "a":
        href = node.get("href", "")
        if href:
            return (f'<a href="{_html.escape(href, quote=True)}" '
                    f'style="color: #1a73e8; text-decoration: underline;">{inner}</a>')
        return inner
    return inner


def _convert_list(node) -> str:
    ordered = node.name == "ol"
    items = []
    for li in node.find_all("li", recursive=False):
        text_parts = []
        nested = []
        for child in li.children:
            if isinstance(child, Tag) and child.name in ("ul", "ol"):
                nested.append(_convert_list(child))
            else:
                text_parts.append(_inline(child))
        items.append("<li>" + "".join(text_parts) + "".join(nested) + "</li>")
    tag = "ol" if ordered else "ul"
    return f"<{tag}>" + "".join(items) + f"</{tag}>"


def _convert_blocks(node, out: list) -> None:
    """递归转换块级元素，生成 QTextBrowser 富文本 HTML。"""
    for child in node.children:
        if isinstance(child, NavigableString):
            text = str(child).strip()
            if text:
                out.append(f'<p style="margin: 4px 0;">{_esc(text)}</p>')
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name
        if name in ("script", "style", "button"):
            continue
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            if name == "h1":
                continue  # 标题单独展示在顶部
            anchor = child.get("id") or child.get("name")
            anchor_html = (f'<a name="{_html.escape(anchor, quote=True)}"></a>'
                           if anchor else "")
            size = {"h2": "18px", "h3": "16px", "h4": "15px",
                    "h5": "14px", "h6": "14px"}[name]
            mt = {"h2": "18px", "h3": "14px", "h4": "10px",
                  "h5": "8px", "h6": "8px"}[name]
            out.append(
                anchor_html
                + f'<p style="font-size: {size}; font-weight: bold; '
                + f'color: #1f2d3d; margin-top: {mt}; margin-bottom: 6px;">'
                + _inline(child) + '</p>'
            )
        elif name == "div" and "code-block" in (child.get("class") or []):
            pre = child.find("pre")
            code = pre.get_text() if pre else child.get_text()
            out.append(_code_block_html(code))
        elif name == "pre":
            out.append(_code_block_html(child.get_text()))
        elif name in ("ul", "ol"):
            out.append(_convert_list(child))
        elif name == "p":
            out.append(f'<p style="margin: 5px 0;">{_inline(child)}</p>')
        elif name == "hr":
            out.append("<hr/>")
        elif name in ("div", "section", "article", "header", "main",
                      "blockquote", "span"):
            _convert_blocks(child, out)
        elif name == "br":
            out.append("<br/>")
        else:
            out.append(f'<p style="margin: 5px 0;">{_inline(child)}</p>')


class HtmlReader(QWidget):
    """应用内简化阅读器：左侧目录 + 右侧正文，替代 QWebEngineView。"""

    def __init__(self, html_path: str, parent=None):
        super().__init__(parent)
        self._html_path = html_path
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._toc = None
        self._content = None
        self._build_ui()

    def _build_ui(self):
        doc_html = load_html_file(self._html_path)
        soup = BeautifulSoup(doc_html, "html.parser")

        h1 = soup.find("h1")
        title = h1.get_text(strip=True) if h1 else (
            soup.title.get_text(strip=True) if soup.title else "帮助文档")

        nav = soup.find("nav", class_="sidebar")
        toc_links = []
        if nav:
            for a in nav.find_all("a", href=True):
                href = a["href"].strip()
                text = a.get_text(strip=True)
                if href.startswith("#") and text:
                    toc_links.append((href, text))

        main_node = soup.find("main") or soup.body or soup
        parts = []
        _convert_blocks(main_node, parts)
        content_html = "".join(parts)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        # 顶部右侧：在系统浏览器中查看完整原网页
        top_row = QHBoxLayout()
        top_row.addStretch(1)
        open_btn = QPushButton("在浏览器中打开")
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setStyleSheet(_OPEN_BTN_STYLE)
        open_btn.clicked.connect(self._open_in_browser)
        top_row.addWidget(open_btn)
        root.addLayout(top_row)

        # 标题
        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setWordWrap(True)
        title_label.setStyleSheet(
            "color: #1f2d3d; font-size: 22px; font-weight: bold; "
            "background: transparent;")
        root.addWidget(title_label)

        body = QHBoxLayout()
        body.setContentsMargins(0, 4, 0, 0)
        body.setSpacing(10)

        if toc_links:
            toc = QTextBrowser()
            toc.setObjectName("tocBrowser")
            toc.setOpenLinks(False)
            toc.setOpenExternalLinks(False)
            toc.setFrameShape(QFrame.Shape.NoFrame)
            toc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            toc.setFixedWidth(190)
            toc.setStyleSheet(_TOC_STYLE)
            items = ['<p style="font-size: 15px; font-weight: bold; color: #1f2d3d; '
                     'margin: 0 0 6px 0;">目录</p>']
            for href, text in toc_links:
                items.append(
                    f'<p style="margin: 5px 0;"><a href="{_html.escape(href, quote=True)}" '
                    f'style="color: #2c3e50; text-decoration: none;">{_esc(text)}</a></p>'
                )
            toc.setHtml("".join(items))
            toc.anchorClicked.connect(self._on_toc_clicked)
            self._toc = toc
            body.addWidget(toc)

        content = QTextBrowser()
        content.setOpenExternalLinks(True)
        content.setFrameShape(QFrame.Shape.NoFrame)
        content.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content.setStyleSheet(_CONTENT_STYLE)
        content.document().setDocumentMargin(6)
        content.setHtml(content_html)
        self._content = content
        body.addWidget(content, 1)

        root.addLayout(body, 1)

    def _on_toc_clicked(self, url: QUrl):
        anchor = url.toString()
        if anchor.startswith("#") and self._content is not None:
            self._content.scrollToAnchor(anchor[1:])

    def _open_in_browser(self):
        url = QUrl.fromLocalFile(os.path.abspath(self._html_path))
        webbrowser.open(url.toString())
