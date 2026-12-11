import html
import mmap
import os
import re
import xml.sax
from xml.sax.handler import ContentHandler
from bs4 import BeautifulSoup
from typing import List

def clean_path(path: str) -> str:
    """安全清理文件路径"""
    path = path.strip().strip("'\"")
    return path

def check_file_extension(file_path: str) -> List[str]:
    """文件格式检查与模块提取"""
    try:
        ext = os.path.splitext(file_path)[1].lower().replace('.', '')
        
        if ext in ['html', 'htm']:
            return extract_module_names_html(file_path)
        elif ext == 'txt':
            return extract_module_names_txt(file_path)
        elif ext == 'xml':
            return extract_module_names_xml(file_path)
        else:
            return []
    except Exception as e:
        raise

def extract_module_names_html(html_file: str) -> List[str]:
    """从HTML文件中提取模块名"""
    try:
        with open(html_file, 'r', encoding='utf-8') as f:
            soup = BeautifulSoup(f, 'html.parser')

        target_table = soup.find('table', class_='testsummary')
        if not target_table:
            return []

        modules_html = []
        for row in target_table.find_all('tr')[1:]:
            first_col = row.find('td')
            if first_col:
                name = first_col.text.strip().replace('\xa0', ' ')
                if name and name not in modules_html:
                    modules_html.append(name)

        return modules_html

    except Exception as e:
        raise

def extract_module_names_txt(txt_file: str) -> List[str]:
    """从TXT文件中提取模块名"""
    try:
        if not os.path.exists(txt_file):
            raise FileNotFoundError(f"文件不存在: {txt_file}")
        if not os.path.isfile(txt_file):
            raise IsADirectoryError(f"路径指向目录: {txt_file}")
            
        modules_txt = []
        with open(txt_file, 'r', encoding='utf-8') as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                
                module_part = line.split('\t')[0]
                if module_part:
                    modules_txt.append(module_part)

        return modules_txt
            
    except Exception as e:
        raise

_XML_NAME_RE = re.compile(rb'name="([^"]*)"')
_XML_ABI_RE = re.compile(rb'abi="([^"]*)"')


def _xml_attr(pattern, tag_bytes, default=""):
    m = pattern.search(tag_bytes)
    if m is None:
        return default
    return html.unescape(m.group(1).decode("utf-8", "replace"))


class _TestIdHandler(ContentHandler):
    """流式收集 CTS Verifier 风格的 TestCase#Test 条目"""

    def __init__(self):
        super().__init__()
        self.tc_stack = []
        self.items = set()

    def startElement(self, name, attrs):
        if name == "TestCase":
            self.tc_stack.append(attrs.get("name", ""))
        elif name == "Test":
            test_name = attrs.get("name", "")
            if test_name:
                tc_name = self.tc_stack[-1] if self.tc_stack else ""
                self.items.add(f"{tc_name}#{test_name}")

    def endElement(self, name):
        if name == "TestCase" and self.tc_stack:
            self.tc_stack.pop()


def _xml_tail_ok(data) -> bool:
    """快速完整性校验：报告应以 </Result> / </TestResult> 结尾"""
    tail = data[-4096:].rstrip()
    return tail.endswith(b"</Result>") or tail.endswith(b"</TestResult>")


def _extract_module_entries_from_data(data):
    """字节扫描 <Module> 标签，返回 (条目列表, 是否找到 Module 标签)"""
    entries = []
    seen = set()
    found_module = False
    pos = data.find(b"<Module ")
    while pos != -1:
        found_module = True
        tag_end = data.find(b">", pos)
        if tag_end == -1:
            break
        tag = data[pos:tag_end + 1]
        mod_name = _xml_attr(_XML_NAME_RE, tag, "")
        abi = _xml_attr(_XML_ABI_RE, tag, "")
        if mod_name:
            entry = (f"{abi} {mod_name}"
                     if abi and abi != "noabi" else mod_name)
            if entry not in seen:
                seen.add(entry)
                entries.append(entry)
        pos = data.find(b"<Module ", pos + 1)
    return sorted(entries), found_module


def extract_module_names_xml(xml_file: str) -> List[str]:
    """从XML文件中提取对比项。

    - tradefed 报告（cts/mcts/gts/vts 等的 test_result.xml，含 <Module> 节点）：
      按模块对比，返回形如 "arm64-v8a CtsFooTestCases" 的条目，
      与 --include-filter 的模块粒度一致。大报告用 mmap 字节扫描，毫秒级完成。
    - 其他 XML（如 CTS Verifier，无 <Module> 节点）：按 TestCase#Test 对比，
      用 SAX 流式提取，避免整树解析占用大内存。
    """
    if not os.path.exists(xml_file):
        raise FileNotFoundError(f"文件不存在: {xml_file}")
    if not os.path.isfile(xml_file):
        raise IsADirectoryError(f"路径指向目录: {xml_file}")

    mm = None
    try:
        if os.path.getsize(xml_file) > 0:
            with open(xml_file, "rb") as f:
                mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    except (OSError, ValueError, MemoryError):
        mm = None

    try:
        if mm is not None:
            entries, found_module = _extract_module_entries_from_data(mm)
            tail_ok = _xml_tail_ok(mm)
        else:
            with open(xml_file, "rb") as f:
                data = f.read()
            entries, found_module = _extract_module_entries_from_data(data)
            tail_ok = _xml_tail_ok(data)
            del data
    finally:
        if mm is not None:
            try:
                mm.close()
            except (BufferError, ValueError):
                pass

    if found_module:
        if not tail_ok:
            # 字节扫描不校验结构，截断/损坏的文件不能静默给出不完整结果
            raise ValueError(f"XML 文件不完整或格式异常: {xml_file}")
        return entries

    # 无 Module 层的报告（如 CTS Verifier）：流式提取 TestCase#Test
    handler = _TestIdHandler()
    xml.sax.parse(xml_file, handler)
    return sorted(handler.items)