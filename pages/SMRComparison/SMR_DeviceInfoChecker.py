# -*- coding: utf-8 -*-
"""
按 CheckSMR14.py 的检查方式实现的判定逻辑（GUI 版）。

与 CheckSMR14.py 保持一致：
  1) 内核检查    —— VintfDeviceInfo 的 os_release 是否一致；
  2) 构建属性    —— security_patch 判断新旧版；新版 base_os 应等于旧版
                    fingerprint、旧版 base_os 应为空；
                    gmsversion / mainline.version / first_api_level 必须一致；
  3) 应用与权限  —— 任何应用「新增/删除」→ 不通过；Priv 应用被实质修改
                    （system_priv / requested_permissions / defined_permissions
                    变化）→ 不通过；普通应用修改、仅版本号或仅权限 flags
                    差异 → 仅提示，不影响判定。

本模块只做判定与文本生成，不做文件查找；目录中的 deviceinfo 文件路径
由 SMR_InfoExtractor 负责定位。

输出文本保持 CheckSMR14.py 的格式不变（GUI 为纯文本，因此不包含 ANSI 颜色码）。
"""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_SKIP = "SKIP"

SMR_MUST_MATCH = [
    "ro.com.google.gmsversion",
    "ro.mainline.version",
    "ro.product.first_api_level",
]

DISPLAY_FIELDS = [
    "ro.build.fingerprint",
    "ro.build.version.security_patch",
    "ro.build.version.base_os",
    "ro.com.google.gmsversion",
    "ro.mainline.version",
    "ro.product.first_api_level",
]

VERSION_NAME_KEYS = ["versionName", "version", "version_name"]


def _fmt(value):
    return "(空)" if value is None or value == "" else value


# =====================================================================
# 通用工具
# =====================================================================
def load_json_file(file_path):
    """加载 JSON 文件；路径为空/不存在/解析失败时返回 None。"""
    if not file_path or not os.path.exists(file_path):
        return None
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        print(f"[错误] JSON 解析失败 ({file_path}): {e}")
        return None
    except Exception as e:
        print(f"[错误] 无法加载文件 {file_path}: {e}")
        return None


def natural_key(value):
    """自然排序键：字符串拆成数字/非数字段，数字按数值比较。"""
    s = str(value)
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def compare_versions(a, b):
    """比较两个版本号，返回 -1 / 0 / 1。"""
    ka, kb = natural_key(a), natural_key(b)
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    return 0


# =====================================================================
# 子项 1：内核检查（VintfDeviceInfo → os_release）
# =====================================================================
def diff_os_release(a, b, path=""):
    """递归比较 os_release，返回 [(字段路径, A值, B值), ...]。"""
    diffs = []
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            pa, pb = a.get(key), b.get(key)
            key_path = f"{path}.{key}" if path else str(key)
            if isinstance(pa, dict) and isinstance(pb, dict):
                diffs.extend(diff_os_release(pa, pb, key_path))
            elif pa != pb:
                diffs.append((key_path, pa, pb))
    elif a != b:
        diffs.append((path or "os_release", a, b))
    return diffs


@dataclass
class KernelCheckResult:
    status: str
    summary: str
    file_a: str = ""
    file_b: str = ""
    os_release_a: Any = None
    os_release_b: Any = None
    diffs: List[Tuple[str, Any, Any]] = field(default_factory=list)
    detail: str = ""

    def format_text(self):
        """输出文本与 CheckSMR14.py 保持一致（无 ANSI 颜色）。"""
        if self.status == STATUS_SKIP:
            return self.summary
        if self.status == STATUS_FAIL:
            if self.diffs:
                lines = ["不符合SMR, 检测到 kernel 差异："]
                for path, va, vb in self.diffs:
                    lines.append(f" {path}:")
                    lines.append(f"   {self.file_a} = {va}")
                    lines.append(f"   {self.file_b} = {vb}")
                return "\n".join(lines)
            return self.detail or self.summary
        return "两个文件中的 kernel (os_release) 相同。"


def check_kernel_files(file_a, file_b):
    """比对两个 VintfDeviceInfo 文件的 os_release。"""
    if not file_a or not file_b:
        return KernelCheckResult(
            STATUS_SKIP,
            "缺少 VintfDeviceInfo.deviceinfo.json，无法比较",
            file_a or "",
            file_b or "",
        )

    data_a = load_json_file(file_a)
    data_b = load_json_file(file_b)
    if data_a is None or data_b is None:
        return KernelCheckResult(STATUS_FAIL, "无法加载文件", file_a, file_b)

    os_a = data_a.get("os_release")
    os_b = data_b.get("os_release")

    if os_a is None and os_b is None:
        return KernelCheckResult(
            STATUS_FAIL,
            "两文件均缺少 os_release",
            file_a,
            file_b,
            detail="两个文件都缺少 'os_release' 字段，无法比较。",
        )
    if os_a is None:
        return KernelCheckResult(
            STATUS_FAIL,
            "文件 A 缺少 os_release",
            file_a,
            file_b,
            os_release_b=os_b,
            detail=f"错误: 在文件 '{file_a}' 中未找到 'os_release'",
        )
    if os_b is None:
        return KernelCheckResult(
            STATUS_FAIL,
            "文件 B 缺少 os_release",
            file_a,
            file_b,
            os_release_a=os_a,
            detail=f"错误: 在文件 '{file_b}' 中未找到 'os_release'",
        )

    diffs = diff_os_release(os_a, os_b)
    if diffs:
        return KernelCheckResult(
            STATUS_FAIL,
            f"检测到 {len(diffs)} 处 kernel 差异",
            file_a,
            file_b,
            os_a,
            os_b,
            diffs,
        )
    return KernelCheckResult(
        STATUS_PASS, "内核 (os_release) 一致", file_a, file_b, os_a, os_b
    )


# =====================================================================
# 子项 2：构建属性检查（PropertyDeviceInfo → ro_property）
# =====================================================================
def load_ro_property(file_path):
    """读取 ro_property 列表，转成 {name: value} 字典。"""
    data = load_json_file(file_path)
    if data is None:
        return None
    props = {}
    for item in data.get("ro_property", []):
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if name is None:
            continue
        props[name] = item.get("value")
    return props


@dataclass
class PropertyCheckResult:
    status: str
    summary: str
    file_a: str = ""
    file_b: str = ""
    field_rows: List[Tuple[str, Any, Any]] = field(default_factory=list)
    issues: List[str] = field(default_factory=list)
    compliant_fingerprint: Optional[str] = None
    patch_equal: bool = False
    note: str = ""

    def format_text(self):
        """输出文本与 CheckSMR14.py 保持一致（无 ANSI 颜色）。"""
        if self.status == STATUS_SKIP:
            return self.summary

        lines = ["【关键字段比对】"]
        for key, va, vb in self.field_rows:
            mark = "相同" if va == vb else "不同"
            lines.append(f"{key} [{mark}]:")
            lines.append(f"  {self.file_a} = {_fmt(va)}")
            lines.append(f"  {self.file_b} = {_fmt(vb)}")
        lines.append("")

        if self.note:
            lines.append(self.note)

        if self.status == STATUS_FAIL:
            if self.issues:
                lines.append("不符合SMR，原因如下：")
                for issue in self.issues:
                    lines.append(f" - {issue}")
            else:
                lines.append(self.summary)
        else:
            lines.append("符合SMR。")
            if self.compliant_fingerprint:
                lines.append(f"{self.compliant_fingerprint} 符合SMR")
        return "\n".join(lines)


def check_property_files(file_a, file_b):
    """按 CheckSMR14 的构建属性规则比对两个 PropertyDeviceInfo 文件。"""
    if not file_a or not file_b:
        return PropertyCheckResult(
            STATUS_SKIP,
            "缺少 PropertyDeviceInfo.deviceinfo.json，无法比较",
            file_a or "",
            file_b or "",
        )

    props_a = load_ro_property(file_a)
    props_b = load_ro_property(file_b)
    if props_a is None or props_b is None:
        return PropertyCheckResult(STATUS_FAIL, "无法加载文件", file_a, file_b)

    field_rows = [
        (key, props_a.get(key), props_b.get(key)) for key in DISPLAY_FIELDS
    ]

    fingerprint_a = props_a.get("ro.build.fingerprint")
    fingerprint_b = props_b.get("ro.build.fingerprint")
    base_os_a = props_a.get("ro.build.version.base_os")
    base_os_b = props_b.get("ro.build.version.base_os")
    sec_a = props_a.get("ro.build.version.security_patch")
    sec_b = props_b.get("ro.build.version.security_patch")

    issues = []
    cmp = compare_versions(sec_a or "", sec_b or "")

    note = ""
    if cmp == 0:
        note = "两份 security_patch 相同，无法判断新旧，跳过 base_os 链检查。"
    else:
        if cmp > 0:
            # A 为新版，B 为旧版
            new_base, new_label = base_os_a, "A"
            old_fp, old_base, old_label = fingerprint_b, base_os_b, "B"
        else:
            # B 为新版，A 为旧版
            new_base, new_label = base_os_b, "B"
            old_fp, old_base, old_label = fingerprint_a, base_os_a, "A"

        # 规则1：新版的 base_os 应等于旧版的 fingerprint
        if new_base != old_fp:
            issues.append(f"base_os 不对：新版({new_label}) base_os 应等于旧版 fingerprint（{old_fp}），实际为 {new_base}")
        # 规则2：旧版的 base_os 应为空
        if old_base:
            issues.append(f"旧版({old_label}) 的 base_os 应为空，实际为 {old_base}")

    # 应保持一致的字段
    for key in SMR_MUST_MATCH:
        va = props_a.get(key)
        vb = props_b.get(key)
        if va != vb:
            issues.append(f"{key} 不一致 ({file_a}={va}, {file_b}={vb})")

    if cmp >= 0:
        compliant_fingerprint = fingerprint_a
    else:
        compliant_fingerprint = fingerprint_b

    status = STATUS_FAIL if issues else STATUS_PASS
    summary = f"{len(issues)} 项不合规" if issues else f"{compliant_fingerprint} 符合SMR"

    return PropertyCheckResult(
        status=status,
        summary=summary,
        file_a=file_a,
        file_b=file_b,
        field_rows=field_rows,
        issues=issues,
        compliant_fingerprint=compliant_fingerprint,
        patch_equal=(cmp == 0),
        note=note,
    )


# =====================================================================
# 子项 3：应用与权限检查（原 VBA 比对逻辑）
# =====================================================================
def normalize_bool(value):
    """把 system_priv 归一化成 bool，兼容各种写法。"""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return bool(value)


def _first(pkg, keys):
    for k in keys:
        v = pkg.get(k)
        if v is not None and str(v).strip() != "":
            return str(v)
    return None


def get_app_version(pkg):
    return _first(pkg, VERSION_NAME_KEYS)


def get_priv(pkg):
    """取应用 system_priv 的布尔值；pkg 为 None 时返回 False。"""
    return normalize_bool(pkg.get("system_priv")) if pkg else False


def load_all_apps(file_path):
    data = load_json_file(file_path)
    if data is None:
        return None
    apps = {}
    for pkg in data.get("package", []):
        if not isinstance(pkg, dict):
            continue
        name = pkg.get("name")
        if name:
            apps[name] = pkg
    return apps


def diff_permissions(list_a, list_b):
    """比较两组权限，兼容 [{"name":...}] 和 ["字符串"] 两种结构。"""

    def to_map(items):
        m = {}
        for it in (items or []):
            if isinstance(it, dict):
                name = it.get("name")
                if name is None:
                    continue
                m[name] = it
            elif isinstance(it, str):
                m[it] = {"name": it}
            else:
                m[str(it)] = {"name": str(it)}
        return m

    map_a = to_map(list_a)
    map_b = to_map(list_b)
    all_names = sorted(set(map_a) | set(map_b))

    only_in_a = []
    only_in_b = []
    modified = []
    flags_only = []

    for perm_name in all_names:
        if perm_name not in map_a:
            only_in_b.append(perm_name)
        elif perm_name not in map_b:
            only_in_a.append(perm_name)
        else:
            p_a, p_b = map_a[perm_name], map_b[perm_name]
            field_diffs = {}
            for field_name in sorted(set(p_a) | set(p_b)):
                va, vb = p_a.get(field_name), p_b.get(field_name)
                if va != vb:
                    field_diffs[field_name] = {"A": va, "B": vb}
            if field_diffs:
                # 除 flags 之外还有实质字段差异 → 计入 modified
                meaningful = {k: v for k, v in field_diffs.items() if k != "flags"}
                if meaningful:
                    modified.append({"name": perm_name, "diffs": field_diffs})
                else:
                    # 仅 flags 不同 → 只展示，不影响判定
                    flags_only.append({"name": perm_name, "diffs": field_diffs})

    return {
        "only_in_a": only_in_a,
        "only_in_b": only_in_b,
        "modified": modified,
        "flags_only": flags_only,
        "has_diff": bool(only_in_a or only_in_b or modified),
    }


@dataclass
class AppDiff:
    name: str
    is_priv: bool
    status: str  # added / removed / modified / skip
    version_a: Optional[str] = None
    version_b: Optional[str] = None
    version_diff: bool = False
    priv_diff: bool = False
    priv_vals: Optional[Dict[str, Any]] = None
    req_diff: Optional[Dict[str, Any]] = None
    def_diff: Optional[Dict[str, Any]] = None


def compare_single_app(pkg_name, pkg_a, pkg_b):
    in_a = pkg_a is not None
    in_b = pkg_b is not None

    is_priv = get_priv(pkg_a) or get_priv(pkg_b)

    if not in_a:
        return AppDiff(
            name=pkg_name,
            is_priv=is_priv,
            status="added",
            version_b=get_app_version(pkg_b),
        )
    if not in_b:
        return AppDiff(
            name=pkg_name,
            is_priv=is_priv,
            status="removed",
            version_a=get_app_version(pkg_a),
        )

    priv_a = get_priv(pkg_a)
    priv_b = get_priv(pkg_b)
    priv_diff = priv_a != priv_b

    req_diff = diff_permissions(
        pkg_a.get("requested_permissions"), pkg_b.get("requested_permissions")
    )
    def_diff = diff_permissions(
        pkg_a.get("defined_permissions"), pkg_b.get("defined_permissions")
    )

    version_a = get_app_version(pkg_a)
    version_b = get_app_version(pkg_b)
    version_diff = version_a != version_b

    # 能触发「不符合判定」的实质差异：权限增删/修改、system_priv 变化
    meaningful = priv_diff or req_diff["has_diff"] or def_diff["has_diff"]
    # 仅展示、不参与判定的差异：仅版本号、或仅 flags
    display_only = (
        version_diff or bool(req_diff["flags_only"]) or bool(def_diff["flags_only"])
    )

    if meaningful or display_only:
        return AppDiff(
            name=pkg_name,
            is_priv=is_priv,
            status="modified" if meaningful else "skip",
            version_a=version_a,
            version_b=version_b,
            version_diff=version_diff,
            priv_diff=priv_diff,
            priv_vals={"A": priv_a, "B": priv_b} if priv_diff else None,
            req_diff=req_diff,
            def_diff=def_diff,
        )
    return None


@dataclass
class PackageCheckResult:
    status: str
    summary: str
    file_a: str = ""
    file_b: str = ""
    added: List[AppDiff] = field(default_factory=list)
    removed: List[AppDiff] = field(default_factory=list)
    priv_modified: List[AppDiff] = field(default_factory=list)
    priv_skip: List[AppDiff] = field(default_factory=list)
    nonpriv_modified: List[AppDiff] = field(default_factory=list)
    nonpriv_skip: List[AppDiff] = field(default_factory=list)
    total_apps_a: int = 0
    total_apps_b: int = 0

    @property
    def has_blocking_diff(self):
        return bool(self.added or self.removed or self.priv_modified)

    @staticmethod
    def _format_perm_diff(title, diff):
        if not diff:
            return []
        only_in_a = diff.get("only_in_a") or []
        only_in_b = diff.get("only_in_b") or []
        modified = diff.get("modified") or []
        flags_only = diff.get("flags_only") or []
        if not (only_in_a or only_in_b or modified or flags_only):
            return []

        lines = [title]
        for idx, perm_name in enumerate(only_in_b, 1):
            prefix = "B+: " if idx == 1 else " "
            lines.append(f"{prefix}{idx}.{perm_name}")
        for idx, perm_name in enumerate(only_in_a, 1):
            prefix = "B-: " if idx == 1 else " "
            lines.append(f"{prefix}{idx}.{perm_name}")
        if modified:
            lines.append("权限属性差异:")
            for mod in modified:
                lines.append(f" {mod['name']}")
                for field_name, vals in mod["diffs"].items():
                    lines.append(f"   {field_name}: A = {vals['A']}")
                    lines.append(f"   {field_name}: B = {vals['B']}")
        if flags_only:
            lines.append("权限 flags 差异（不影响 SMR 判定）:")
            for mod in flags_only:
                lines.append(f" {mod['name']}")
                for field_name, vals in mod["diffs"].items():
                    lines.append(f"   {field_name}: A = {vals['A']}")
                    lines.append(f"   {field_name}: B = {vals['B']}")
        return lines

    def _format_app_diff(self, app):
        lines = [app.name]

        if app.version_diff:
            lines.append(f"A Version: {app.version_a}")
            lines.append(f"B Version: {app.version_b}")

        if app.priv_diff and app.priv_vals:
            lines.append(
                f"system_priv 属性差异: A = {app.priv_vals['A']}, "
                f"B = {app.priv_vals['B']}"
            )

        lines.extend(self._format_perm_diff("requested_permissions:", app.req_diff))
        lines.extend(self._format_perm_diff("defined_permissions:", app.def_diff))
        return lines

    def _format_group(self, group_title, added, removed, modified, skip):
        total = len(added) + len(removed) + len(modified) + len(skip)
        lines = [f"{group_title} (共 {total} 个应用存在差异)"]

        if added:
            lines.append("[B+] 新增APP (仅在 <文件B> 中存在)")
            for idx, app in enumerate(added, 1):
                lines.append(f"{idx}.{app.name}")
            lines.append("")

        if removed:
            lines.append("[B-] 移除APP (仅在 <文件A> 中存在)")
            for idx, app in enumerate(removed, 1):
                lines.append(f"{idx}.{app.name}")
            lines.append("")

        for app in modified:
            lines.append("")
            lines.extend(self._format_app_diff(app))

        for app in skip:
            lines.append("")
            lines.extend(self._format_app_diff(app))
            lines.append("  （仅版本号/flags 差异，不影响 SMR 判定）")

        return lines

    def format_text(self):
        """输出文本与 CheckSMR14.py 保持一致（无 ANSI 颜色）。"""
        if self.status == STATUS_SKIP:
            return self.summary

        lines = []
        lines.extend(
            self._format_group(
                "【System Priv 应用差异】",
                [a for a in self.added if a.is_priv],
                [a for a in self.removed if a.is_priv],
                self.priv_modified,
                self.priv_skip,
            )
        )
        lines.append("")
        lines.extend(
            self._format_group(
                "【其他普通应用 (Non-Priv Apps) 差异】",
                [a for a in self.added if not a.is_priv],
                [a for a in self.removed if not a.is_priv],
                self.nonpriv_modified,
                self.nonpriv_skip,
            )
        )
        lines.append("")
        lines.append(
            f"新增/删除应用: {len(self.added) + len(self.removed)} 个；"
            f"Priv 应用修改: {len(self.priv_modified)} 个；"
            f"Priv 仅版本/flags 差异(跳过): {len(self.priv_skip)} 个；"
            f"普通应用差异(仅提示): "
            f"{len(self.nonpriv_modified) + len(self.nonpriv_skip)} 个"
        )
        if self.status == STATUS_FAIL:
            if self.has_blocking_diff:
                lines.append("应用存在增删或 Priv 应用被修改，不符合 SMR。")
            else:
                lines.append(self.summary)
        else:
            lines.append("应用无增删且 Priv 应用无修改，符合 SMR。")
        return "\n".join(lines)


def compare_app_maps(apps_a, apps_b):
    """比较两个 {应用名: 包信息} 映射，返回 PackageCheckResult。"""
    all_names = sorted(set(apps_a) | set(apps_b))
    result = PackageCheckResult(
        status=STATUS_PASS,
        summary="",
        total_apps_a=len(apps_a),
        total_apps_b=len(apps_b),
    )

    for app_name in all_names:
        app_diff = compare_single_app(app_name, apps_a.get(app_name), apps_b.get(app_name))
        if not app_diff:
            continue

        if app_diff.status == "added":
            result.added.append(app_diff)
        elif app_diff.status == "removed":
            result.removed.append(app_diff)
        elif app_diff.status == "modified" and app_diff.is_priv:
            result.priv_modified.append(app_diff)
        elif app_diff.status == "skip" and app_diff.is_priv:
            result.priv_skip.append(app_diff)
        elif app_diff.status == "modified":
            result.nonpriv_modified.append(app_diff)
        else:
            result.nonpriv_skip.append(app_diff)

    if result.has_blocking_diff:
        result.status = STATUS_FAIL
        # 与 CheckSMR14 一致：先 Priv 组、后普通组，组内按应用名排序
        added_removed = sorted(
            [a for a in result.added + result.removed if a.is_priv],
            key=lambda a: a.name,
        ) + sorted(
            [a for a in result.added + result.removed if not a.is_priv],
            key=lambda a: a.name,
        )
        reasons = []
        if added_removed:
            names = ", ".join(a.name for a in added_removed)
            reasons.append(f"应用增删 {len(added_removed)} 个: {names}")
        if result.priv_modified:
            names = ", ".join(a.name for a in result.priv_modified)
            reasons.append(f"Priv 应用修改 {len(result.priv_modified)} 个: {names}")
        result.summary = "；".join(reasons)
    else:
        result.status = STATUS_PASS
        result.summary = "应用无增删且 Priv 应用无修改"

    return result


def check_package_files(file_a, file_b):
    """比对各含 "package" 列表的两个 PackageDeviceInfo 文件。"""
    if not file_a or not file_b:
        return PackageCheckResult(
            STATUS_SKIP,
            "缺少 PackageDeviceInfo.deviceinfo.json，无法比较",
            file_a or "",
            file_b or "",
        )

    apps_a = load_all_apps(file_a)
    apps_b = load_all_apps(file_b)
    if apps_a is None or apps_b is None:
        return PackageCheckResult(STATUS_FAIL, "无法加载 PackageDeviceInfo 文件", file_a, file_b)

    result = compare_app_maps(apps_a, apps_b)
    result.file_a = file_a
    result.file_b = file_b
    return result
