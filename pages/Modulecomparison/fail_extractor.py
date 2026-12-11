"""FAIL 项提取与对比。

从测试报告（test_result.xml 等）中提取 FAIL 项，并对比新旧两份报告的
FAIL 项是否完全一致。解析语义与项目根目录的 gms_fail.py 一致。

使用标准库 expat 流式解析：逐元素读取、不构建 XML 树，内存占用低；
保证按真实 XML 结构解析，不做任何格式假设。
支持：
  - tradefed 格式（Module > TestCase > Test，Test result="fail"）
  - 其他包含 <TestCase>/<Test> 节点的 XML（如 CTS Verifier 报告）
"""

import html
import os
import threading
from xml.parsers import expat

# 已知结果值（小写比较）；只有 fail 是真正的失败
KNOWN_RESULTS = ("pass", "fail", "assumption_failure", "ignored")


class FailItem:
    """单条 FAIL 项"""

    def __init__(self, module, module_name, testcase, test, message=""):
        self.module = module          # 含 abi 的模块显示名，如 CtsNetTestCases[arm64-v8a]
        self.module_name = module_name  # 不含 abi 的原始模块名
        self.testcase = testcase      # 用例类名
        self.test = test              # 方法名 / 测试名
        self.message = message        # Failure 的 message，缺省时取堆栈首行

    @property
    def key(self):
        """用于跨报告对比的身份标识（不含错误消息）"""
        return (self.module, self.testcase, self.test)


class ReportFails:
    """单份报告的 FAIL 提取结果"""

    def __init__(self, path):
        self.path = path
        self.device = ""
        self.counts = {}
        self.fails = []
        self.aborted_modules = []  # done="false" 的模块: [(显示名, 原因)]

    @property
    def fail_count(self):
        return self.counts.get("fail", 0)

    @property
    def total(self):
        return sum(self.counts.values())

    @property
    def fail_modules(self):
        mods = []
        for item in self.fails:
            if item.module and item.module not in mods:
                mods.append(item.module)
        for mod, _reason in self.aborted_modules:
            if mod not in mods:
                mods.append(mod)
        return mods

    @property
    def has_fail(self):
        return bool(self.fails or self.aborted_modules)


def counts_line(report):
    """统计行：共 N 项 | PASS x | FAIL y ..."""
    parts = [f"共 {report.total} 项",
             f"PASS {report.counts.get('pass', 0)}",
             f"FAIL {report.fail_count}"]
    if report.counts.get("assumption_failure"):
        parts.append(f"SKIP(Assumption) {report.counts['assumption_failure']}")
    if report.counts.get("ignored"):
        parts.append(f"IGNORED {report.counts['ignored']}")
    for key, value in report.counts.items():
        if key not in KNOWN_RESULTS and value:
            parts.append(f"{key} {value}")
    return "  |  ".join(parts)


class _FailReportHandler:
    """expat 流式处理器：逐元素提取 FAIL 项，不构建 XML 树"""

    def __init__(self, report):
        self.report = report
        self.seen_fails = set()
        # 模块上下文栈 [{name, display, done, executed, has_fail, reason_parts}]
        self.module_stack = []
        # TestCase 名称栈（大多数报告中无嵌套）
        self.tc_stack = []
        # 当前 <Test> 的状态 {name, result, failure_message, stack_parts}
        self.current_test = None
        # 当前正接收文本的缓冲区（StackTrace 内容）
        self.capture = None
        # 报告是否包含 Module 层（tradefed 格式）
        self.saw_module = False

    # ------------------------------------------------------------ 解析回调

    def start_element(self, name, attrs):
        if name == "Module":
            self.saw_module = True
            mod_name = attrs.get("name", "?")
            abi = attrs.get("abi", "")
            display = mod_name if not abi or abi == "noabi" else f"{mod_name}[{abi}]"
            self.module_stack.append({
                'name': mod_name,
                'display': display,
                'done': (attrs.get("done", "true") or "true").lower() != "false",
                'executed': 0,
                'has_fail': False,
                'reason_parts': [],
            })
        elif name == "TestCase":
            self.tc_stack.append(attrs.get("name", "?"))
        elif name == "Test":
            self.current_test = {
                'name': attrs.get("name", "?"),
                'result': (attrs.get("result") or "unknown").lower(),
                'failure_message': "",
                'stack_parts': [],
            }
        elif name == "Failure":
            if self.current_test is not None:
                self.current_test['failure_message'] = (attrs.get("message") or "").strip()
        elif name == "StackTrace":
            if self.current_test is not None:
                self.capture = self.current_test['stack_parts']
            elif self.module_stack and not self.tc_stack:
                # 模块级堆栈（模块未跑完的原因）
                self.capture = self.module_stack[-1]['reason_parts']
        elif name == "Build":
            self.report.device = attrs.get("build_fingerprint", "")

    def end_element(self, name):
        if name == "Test":
            self._finish_test()
        elif name == "TestCase":
            if self.tc_stack:
                self.tc_stack.pop()
        elif name == "StackTrace":
            self.capture = None
        elif name == "Module":
            ctx = self.module_stack.pop() if self.module_stack else None
            # 模块整体没跑完（崩溃/超时等）且没有具体失败用例；
            # 0 条用例且无原因说明只是本次没执行，不算失败
            if ctx is not None and not ctx['done'] and not ctx['has_fail']:
                reason = "".join(ctx['reason_parts']).strip()
                if reason or ctx['executed'] > 0:
                    self.report.aborted_modules.append((ctx['display'], reason))

    def character_data(self, data):
        if self.capture is not None:
            self.capture.append(data)

    # ------------------------------------------------------------ 内部

    def _finish_test(self):
        """<Test> 结束时统计结果并记录 FAIL 项（语义与 gms_fail.py 一致）"""
        test = self.current_test
        self.current_test = None
        if test is None:
            return

        ctx = self.module_stack[-1] if self.module_stack else None
        if ctx is None and self.saw_module:
            # tradefed 报告中 Module 之外的 Test 不计（与 gms_fail 一致）
            return

        result = test['result']
        self.report.counts[result] = self.report.counts.get(result, 0) + 1
        if ctx is not None:
            ctx['executed'] += 1

        if result != "fail":
            return
        if ctx is not None:
            ctx['has_fail'] = True

        stack = "".join(test['stack_parts']).strip()
        message = test['failure_message']
        if not message and stack:
            message = stack.splitlines()[0].strip()
        # 部分用例会把报错文本 HTML 转义后再写入日志（&lt; 等），做一次还原
        message = html.unescape(message)

        module_display = ctx['display'] if ctx else ""
        module_name = ctx['name'] if ctx else ""
        tc_name = self.tc_stack[-1] if self.tc_stack else "?"
        dedup = (module_display, tc_name, test['name'], message)
        if dedup not in self.seen_fails:
            self.seen_fails.add(dedup)
            self.report.fails.append(FailItem(module_display, module_name,
                                              tc_name, test['name'], message))


def _extract_fails_expat(xml_path):
    """用 expat 流式解析 XML，提取 FAIL 项。

    返回 (ReportFails, None)；解析失败返回 (None, 错误信息)。
    """
    report = ReportFails(xml_path)
    handler = _FailReportHandler(report)

    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.StartElementHandler = handler.start_element
    parser.EndElementHandler = handler.end_element
    parser.CharacterDataHandler = handler.character_data

    try:
        with open(xml_path, "rb") as fh:
            parser.ParseFile(fh)
    except (expat.ExpatError, OSError) as exc:
        return None, f"解析失败: {xml_path}\n{exc}"
    except MemoryError:
        return None, f"内存不足，无法解析报告: {xml_path}"
    except Exception as exc:
        return None, f"解析报告时出错: {xml_path}\n{exc}"

    if report.total == 0:
        return None, f"未找到任何 <Test> 测试结果节点: {xml_path}"

    return report, None


_CACHE = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 8


def _cache_key(xml_path):
    st = os.stat(xml_path)
    return (os.path.abspath(xml_path), st.st_size, st.st_mtime_ns)


def extract_fails(xml_path):
    """解析 XML 报告并提取 FAIL 项。

    使用标准库 expat 流式解析，按真实 XML 结构读取，结果与 gms_fail.py
    一致（大报告约 12 秒/GB，在后台线程执行，不卡界面）。
    结果按 (路径, 大小, 修改时间) 缓存，重复提取同一文件瞬时完成。

    返回 (ReportFails, None)；解析失败返回 (None, 错误信息)。
    """
    if not xml_path:
        return None, "请先选择 XML 报告文件"
    if not os.path.exists(xml_path):
        return None, f"文件不存在: {xml_path}"
    if not os.path.isfile(xml_path):
        return None, f"路径不是文件: {xml_path}"

    try:
        key = _cache_key(xml_path)
    except OSError:
        key = None
    if key is not None:
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
        if cached is not None:
            return cached, None

    report, error = _extract_fails_expat(xml_path)
    if report is None:
        return None, error

    if key is not None:
        with _CACHE_LOCK:
            _CACHE[key] = report
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.pop(next(iter(_CACHE)))

    return report, None


def format_fail_list(report):
    """把一份报告的 FAIL 项按模块分组格式化为文本（只列 测试类#方法名）。"""
    lines = [counts_line(report)]
    if report.fail_modules:
        lines.append(f"失败模块: {', '.join(report.fail_modules)}")
    lines.append("-" * 80)

    if not report.fails and not report.aborted_modules:
        lines.append("无 FAIL 项 ✅")
        return "\n".join(lines)

    groups = {}
    order = []
    for item in report.fails:
        key = item.module_name or item.module
        if key not in groups:
            groups[key] = []
            order.append(key)
        line = f"{item.testcase}#{item.test}"
        if line not in groups[key]:
            groups[key].append(line)

    for key in order:
        if key:
            lines.append(key)
        lines.extend(groups[key])
    for mod, _reason in report.aborted_modules:
        lines.append(f"[模块未完成] {mod}")
    return "\n".join(lines)


def format_fail_items(items, aborted_modules=()):
    """把差异 FAIL 项逐条格式化；无差异时返回“无差异”。"""
    lines = []
    for item in items:
        lines.append(f"{item.module} > {item.testcase}#{item.test}"
                     if item.module else f"{item.testcase}#{item.test}")
    lines.extend(f"[模块未完成] {mod}" for mod in aborted_modules)
    return "\n".join(lines) if lines else "无差异"


# 已知架构后缀，仅剥离这些后缀，避免误删模块名自带的 [instant] 等后缀
ABI_SUFFIXES = ('arm64-v8a', 'armeabi-v7a', 'armeabi',
                'x86_64', 'x86', 'mips64', 'mips', 'riscv64')


def _base_module_name(module_display):
    """从含 abi 的模块显示名中取出模块名（只去掉 [abi] 后缀）"""
    if not module_display:
        return module_display
    for abi in ABI_SUFFIXES:
        suffix = f"[{abi}]"
        if module_display.endswith(suffix):
            return module_display[:-len(suffix)]
    return module_display


def build_fail_include_filter_commands(items, aborted_modules=()):
    """为独有 FAIL 项生成 --include-filter 重测命令。

    单项格式: --include-filter "模块名称 测试类#方法名"
    未完成模块按整个模块生成: --include-filter "模块名称"
    """
    commands = []
    seen = set()
    for item in items:
        module = item.module_name or _base_module_name(item.module)
        target = f"{item.testcase}#{item.test}"
        command = (f'--include-filter "{module} {target}"' if module
                   else f'--include-filter "{target}"')
        if command not in seen:
            seen.add(command)
            commands.append(command)
    for module_display in aborted_modules:
        command = f'--include-filter "{_base_module_name(module_display)}"'
        if command not in seen:
            seen.add(command)
            commands.append(command)
    return commands


def compare_fail_reports(old_report, new_report):
    """对比两份报告的 FAIL 项，判断是否完全一致。

    以 (模块, 测试类, 方法名) 作为 FAIL 项身份，忽略错误消息差异；
    未完成模块（done="false"）也纳入对比。
    """
    new_keys = {item.key for item in new_report.fails}
    old_keys = {item.key for item in old_report.fails}
    new_aborted = {mod for mod, _reason in new_report.aborted_modules}
    old_aborted = {mod for mod, _reason in old_report.aborted_modules}

    old_only = [item for item in old_report.fails if item.key not in new_keys]
    new_only = [item for item in new_report.fails if item.key not in old_keys]
    old_only_aborted = [mod for mod, _reason in old_report.aborted_modules
                        if mod not in new_aborted]
    new_only_aborted = [mod for mod, _reason in new_report.aborted_modules
                        if mod not in old_aborted]

    identical = not (old_only or new_only or old_only_aborted or new_only_aborted)

    return {
        'identical': identical,
        'old_only': old_only,
        'new_only': new_only,
        'old_only_aborted': old_only_aborted,
        'new_only_aborted': new_only_aborted,
    }


def _report_summary(report):
    """单份报告的一句话摘要"""
    text = f"共 {report.total} 项，FAIL {report.fail_count} 项"
    if report.aborted_modules:
        text += f"，未完成模块 {len(report.aborted_modules)} 个"
    return text


def build_verdict_text(old_report, new_report, comparison):
    """生成 FAIL 项对比结论文本"""
    if comparison['identical']:
        lines = [
            "FAIL 项对比结果: 完全一致 ✅",
            f"旧文件: {_report_summary(old_report)}",
            f"新文件: {_report_summary(new_report)}",
        ]
    else:
        old_diff = len(comparison['old_only']) + len(comparison['old_only_aborted'])
        new_diff = len(comparison['new_only']) + len(comparison['new_only_aborted'])
        lines = [
            "FAIL 项对比结果: 不一致 ❌",
            f"旧文件: {_report_summary(old_report)}",
            f"新文件: {_report_summary(new_report)}",
            f"仅旧文件存在的 FAIL 项: {old_diff} 项",
            f"仅新文件存在的 FAIL 项: {new_diff} 项",
            "（独有项明细见上方左右差异区，重测命令如下）",
        ]
    return "\n".join(lines)
