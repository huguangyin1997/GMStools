import os
import sys
from datetime import datetime
from .SMR_FileUtils import SMR_FileUtils
from .BCompare_Feature import FeatureComparator
from .BCompare_Package import PackageComparator
from .SMR_InfoExtractor import SMR_InfoExtractor
from .SMR_ReportGenerator import SMR_ReportGenerator
from .SMR_PatchChecker import SMR_PatchChecker
from .SMR_DeviceInfoChecker import (
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_SKIP,
    check_kernel_files,
    check_package_files,
    check_property_files,
)


class SMR_Analyzer:
    """SMR对比分析器 - 主控制器"""
    
    def __init__(self):
        """
        初始化分析器（不再使用网络时间参数）
        """
        self.file_utils = SMR_FileUtils()
        self.feature_comparator = FeatureComparator()
        self.package_comparator = PackageComparator()
        self.info_extractor = SMR_InfoExtractor(self.file_utils)
        self.report_generator = SMR_ReportGenerator()
        self.patch_checker = SMR_PatchChecker()  # 不再传递参数
    
    def analyze_directories(self, mr_dir, smr_dir):
        """分析两个目录中的JSON文件"""
        # 检查目录是否存在
        if not os.path.exists(mr_dir):
            return None, f"错误: MR报告目录不存在\n目录: {mr_dir}"
        
        if not os.path.exists(smr_dir):
            return None, f"错误: SMR报告目录不存在\n目录: {smr_dir}"
        
        try:
            # 开始分析
            current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            
            # 获取安全补丁日期
            mr_security_patch = self.info_extractor.extract_security_patch(mr_dir)
            smr_security_patch = self.info_extractor.extract_security_patch(smr_dir)
            
            # 获取详细的验证结果
            strict_patch_result = self.patch_checker.compare_patches(
                mr_security_patch, smr_security_patch
            )
            
            # 获取MR报告的Fingerprint和SMR的GenericDeviceInfo信息
            mr_fingerprint = self.info_extractor.extract_fingerprint_from_html(mr_dir)
            smr_generic_info = self.info_extractor.extract_generic_info(smr_dir)
            
            # 分析MR报告文件（用于日志记录，不在GUI显示）
            mr_report_info = self.info_extractor.analyze_report_files(
                "MR报告", mr_dir, "MR", mr_security_patch, mr_fingerprint
            )
            
            # 分析SMR报告文件（用于日志记录，不在GUI显示）
            smr_report_info = self.info_extractor.analyze_report_files(
                "SMR报告", smr_dir, "SMR", smr_security_patch, smr_generic_info
            )
            
            # 执行对比分析：CheckSMR14 三个子项 + 附加检查
            (
                comparison_text,
                script_results,
                extra_results,
                warnings_dict,
                smr_conclusion,
            ) = self._perform_comparison_analysis(
                mr_dir, smr_dir,
                mr_security_patch, smr_security_patch,
                strict_patch_result
            )

            # 生成最终判定：以 CheckSMR14 总体结论为准，附加检查单独展示
            final_verdict_text = self._add_final_comprehensive_verdict(
                strict_patch_result, script_results, extra_results,
                warnings_dict, smr_conclusion
            )
            
            # 创建完整的分析日志：CheckSMR14 主检查在前，其余信息作为辅助
            complete_log = f"分析开始时间: {current_time}\n"
            complete_log += comparison_text
            complete_log += "\n" + "=" * 50 + "\n"
            complete_log += "【辅助信息】\n"
            complete_log += "=" * 50 + "\n"
            complete_log += mr_report_info
            complete_log += smr_report_info
            complete_log += f"\n分析完成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            
            # 将最终判定结果返回到错误信息区域
            return complete_log, final_verdict_text
            
        except Exception as e:
            # 捕获分析过程中的异常
            error_msg = f"分析过程中发生错误:\n{str(e)}"
            import traceback
            error_details = traceback.format_exc()
            print(f"详细错误信息:\n{error_details}")  # 调试信息
            return None, error_msg
    
    def _perform_comparison_analysis(self, mr_dir, smr_dir, mr_security_patch,
                                    smr_security_patch,
                                    strict_patch_result):
        """执行对比分析，返回分析文本、CheckSMR14 子项结果、附加检查结果和警告字典"""
        result_text = ""

        # 初始化警告字典（辅助检查信息）
        warnings_dict = {}

        # ===== 辅助检查：安全补丁（详细输出放到辅助功能部分） =====
        security_patch_result = "PASS" if strict_patch_result['all_checks_passed'] else "FAIL"
        patch_text = "安全补丁日期对比:\n"
        patch_text += f"  MR安全补丁:  {mr_security_patch}\n"
        patch_text += f"  SMR安全补丁: {smr_security_patch}\n"
        patch_text += f"  参考时间: {self.patch_checker.reference_time.strftime('%Y-%m-%d %H:%M:%S')} ({self.patch_checker.time_message})\n"

        if strict_patch_result['all_checks_passed']:
            if strict_patch_result.get('has_warning', False):
                # 收集警告信息
                warning_msg = ""
                if strict_patch_result['smr'].get('warning'):
                    warning_msg = strict_patch_result['smr']['message']
                elif strict_patch_result['mr'].get('warning'):
                    warning_msg = strict_patch_result['mr']['message']
                else:
                    warning_msg = "安全补丁存在警告（超过30天但未超过40天）"
                warnings_dict["安全补丁"] = warning_msg

                patch_text += "  ⚠️ PASS with warning: 安全补丁检查通过但存在警告（请查看详细信息）\n"
                if strict_patch_result['smr'].get('warning'):
                    patch_text += f"      SMR警告: {strict_patch_result['smr']['message']}\n"
                if strict_patch_result['mr'].get('warning'):
                    patch_text += f"      MR警告: {strict_patch_result['mr']['message']}\n"
            else:
                patch_text += "  ✅ PASS: 所有安全补丁检查通过\n"
        else:
            patch_text += "  ❌ FAIL: 安全补丁检查未通过\n"
            # 显示失败原因
            fail_reasons = []
            if not strict_patch_result['mr']['is_valid']:
                fail_reasons.append(f"MR: {strict_patch_result['mr']['message']}")
            if not strict_patch_result['smr']['is_valid']:
                fail_reasons.append(f"SMR: {strict_patch_result['smr']['message']}")
            if not strict_patch_result['comparison']['is_valid']:
                fail_reasons.append(f"对比: {strict_patch_result['comparison']['message']}")
            if fail_reasons:
                patch_text += "    失败原因:\n"
                for reason in fail_reasons:
                    patch_text += f"      - {reason}\n"

        patch_text += "\n"

        # ===== CheckSMR14 三个子项（输出格式与 CheckSMR14.py 保持一致） =====
        checks = [
            (
                "vintf",
                "【SMR 子项 1/3 · 内核检查 (VintfDeviceInfo → os_release)】",
                check_kernel_files,
            ),
            (
                "property",
                "【SMR 子项 2/3 · 构建属性检查 (PropertyDeviceInfo → ro_property)】",
                check_property_files,
            ),
            (
                "package",
                "【SMR 子项 3/3 · 应用与权限检查 (PackageDeviceInfo → package)】",
                check_package_files,
            ),
        ]

        script_summaries = []
        smr_detail = ""
        package_tail_text = ""

        for keyword, title, check_fn in checks:
            file_a = self.info_extractor.find_deviceinfo_by_keyword(mr_dir, keyword)
            file_b = self.info_extractor.find_deviceinfo_by_keyword(smr_dir, keyword)
            check_result = check_fn(file_a, file_b)

            result_text += "=" * 60 + "\n"
            result_text += title + "\n"
            result_text += "=" * 60 + "\n"

            if file_a is None and file_b is None:
                result_text += "[跳过] 两个目录都没找到这类文件。\n"
                status, summary = STATUS_SKIP, "未找到这类文件"
            elif file_a is None or file_b is None:
                missing_dir = mr_dir if file_a is None else smr_dir
                result_text += f"[跳过] {missing_dir} 里缺少这类文件。\n"
                status, summary = STATUS_SKIP, "缺少配对文件"
            else:
                result_text += f"比对: {file_a}\n      {file_b}\n"
                result_text += check_result.format_text() + "\n"
                status, summary = check_result.status, check_result.summary
                if keyword == "property" and status == STATUS_PASS:
                    smr_detail = summary
                if keyword == "package":
                    package_tail_text = self._build_package_tail_text(
                        file_a, file_b, check_result
                    )

            script_summaries.append((title, status, summary))
            result_text += "\n"

        # ===== 辅助检查：Release (SDK) =====
        mr_release_sdk = self.info_extractor.extract_release_sdk(mr_dir)
        smr_release_sdk = self.info_extractor.extract_release_sdk(smr_dir)

        release_sdk_result = "PASS"
        if mr_release_sdk == "未找到" or smr_release_sdk == "未找到":
            release_sdk_result = "FAIL"
            release_sdk_message = "未找到Release (SDK)信息 (test_result.xml中的build_version_release/build_version_sdk)"
        elif mr_release_sdk != smr_release_sdk:
            release_sdk_result = "FAIL"
            release_sdk_message = "Release (SDK)不一致"
        else:
            release_sdk_message = "Release (SDK)严格一致"

        release_sdk_text = "Release (SDK)对比:\n"
        release_sdk_text += f"  MR Release (SDK):  {mr_release_sdk}\n"
        release_sdk_text += f"  SMR Release (SDK): {smr_release_sdk}\n"
        if release_sdk_result == "PASS":
            release_sdk_text += f"  ✅ PASS: {release_sdk_message}\n"
        else:
            release_sdk_text += f"  ❌ FAIL: {release_sdk_message}\n"
            if mr_release_sdk != "未找到" and smr_release_sdk != "未找到":
                release_sdk_text += f"     MR:  {mr_release_sdk}\n"
                release_sdk_text += f"     SMR: {smr_release_sdk}\n"
        release_sdk_text += "\n"

        # ===== 辅助检查：Feature DeviceInfo =====
        mr_feature_file, _ = self.file_utils.find_json_files_in_directory(mr_dir)
        smr_feature_file, _ = self.file_utils.find_json_files_in_directory(smr_dir)

        feature_text = "Feature DeviceInfo 对比:\n"
        if mr_feature_file and smr_feature_file:
            feature_result_status, feature_result_text = self._compare_feature_files(
                mr_feature_file, smr_feature_file
            )
            feature_text += feature_result_text + "\n" + "=" * 50 + "\n\n"
        else:
            feature_result_status = STATUS_FAIL
            feature_text += "  警告: 未找到 FeatureDeviceInfo.deviceinfo.json\n\n"

        # ===== CheckSMR14 总体结论 =====
        script_results = {
            "内核检查 (os_release)": script_summaries[0][1],
            "构建属性 (ro_property)": script_summaries[1][1],
            "应用与权限 (package)": script_summaries[2][1],
        }

        failed = [
            (name, summary)
            for name, status, summary in script_summaries
            if status == STATUS_FAIL
        ]
        skipped = [
            (name, summary)
            for name, status, summary in script_summaries
            if status == STATUS_SKIP
        ]

        conclusion_lines = []
        if failed:
            conclusion_lines.append("不符合 SMR，未通过子项：")
            for name, summary in failed:
                conclusion_lines.append(f" - {name}: {summary}")
        elif skipped:
            conclusion_lines.append("无法完整判断 SMR，缺少以下子项的文件：")
            for name, summary in skipped:
                conclusion_lines.append(f" - {name}: {summary}")
        else:
            conclusion_lines.append("符合 SMR。")
            if smr_detail:
                conclusion_lines.append(smr_detail)
        smr_conclusion = "\n".join(conclusion_lines)

        result_text += "=" * 60 + "\n"
        result_text += "【SMR 总体结论】\n"
        result_text += "=" * 60 + "\n"
        result_text += smr_conclusion + "\n"

        # ===== 辅助功能（不参与 SMR 判定） =====
        result_text += "\n" + "=" * 60 + "\n"
        result_text += "【辅助功能（不参与 SMR 判定）】\n"
        result_text += "=" * 60 + "\n\n"
        result_text += patch_text
        result_text += release_sdk_text
        result_text += feature_text
        if package_tail_text:
            result_text += package_tail_text

        extra_results = {
            "安全补丁": security_patch_result,
            "Release (SDK)": release_sdk_result,
            "Feature DeviceInfo": feature_result_status,
        }

        return result_text, script_results, extra_results, warnings_dict, smr_conclusion
    
    def _add_final_comprehensive_verdict(self, strict_patch_result, script_results=None,
                                         extra_results=None, warnings_dict=None,
                                         smr_conclusion=""):
        """生成最终判定：以 CheckSMR14 总体结论为准，附加检查单独展示"""
        if script_results is None:
            script_results = {}
        if extra_results is None:
            extra_results = {}
        if warnings_dict is None:
            warnings_dict = {}

        icons = {STATUS_PASS: "✅", STATUS_FAIL: "❌", STATUS_SKIP: "⚠️"}

        result = "=" * 50 + "\n"
        result += "【SMR 总体结论】\n"
        result += "=" * 50 + "\n"
        result += (smr_conclusion or "（未生成结论）") + "\n\n"

        result += "=" * 50 + "\n"
        result += "CheckSMR 子项结果:\n"
        result += "=" * 50 + "\n"
        for name, status in script_results.items():
            result += f"{icons.get(status, '❓')} {name}: {status}\n"

        result += "\n" + "=" * 50 + "\n"
        result += "辅助功能结果（不参与 SMR 判定）:\n"
        result += "=" * 50 + "\n"

        # 安全补丁（带警告处理）
        if strict_patch_result['all_checks_passed']:
            if strict_patch_result.get('has_warning', False):
                warning_msg = warnings_dict.get("安全补丁", "存在警告")
                result += f"⚠️ 安全补丁: PASS ({warning_msg})\n"
            else:
                result += "✅ 安全补丁: PASS\n"
        else:
            result += "❌ 安全补丁: FAIL\n"
            # 显示失败原因（如 SMR 安全patch 已过期）
            for key, label in (("mr", "MR"), ("smr", "SMR"), ("comparison", "对比")):
                item = strict_patch_result.get(key) or {}
                if not item.get("is_valid", True):
                    result += f"    - {label}: {item.get('message', '')}\n"

        for name, status in extra_results.items():
            if name == "安全补丁":
                continue
            result += f"{icons.get(status, '❓')} {name}: {status}\n"

        result += "=" * 50
        return result
    
    def _compare_feature_files(self, mr_feature_file, smr_feature_file):
        """对比Feature文件"""
        feature_result_status = "未知"
        
        # 读取JSON数据
        mr_feature_data = self.file_utils.read_json_file(mr_feature_file)
        smr_feature_data = self.file_utils.read_json_file(smr_feature_file)
        
        if mr_feature_data and smr_feature_data:
            feature_result_text = self.feature_comparator.compare(mr_feature_data, smr_feature_data)
            
            # 从Feature对比结果中提取状态
            if "失败" in feature_result_text or "FAIL" in feature_result_text:
                feature_result_status = "FAIL"
            elif "成功" in feature_result_text or "PASS" in feature_result_text:
                feature_result_status = "PASS"
            else:
                feature_result_status = "未知"
        else:
            feature_result_text = "Feature文件读取失败"
            feature_result_status = "FAIL"
        
        return feature_result_status, feature_result_text
    
    def _build_package_tail_text(self, mr_package_file, smr_package_file, app_check):
        """应用与权限的详细差异包列表（GUI 附加信息，CheckSMR 输出格式不变）"""
        try:
            # 使用新的compare_files方法生成详细差异列表
            package_result_obj = self.package_comparator.compare_files(
                mr_package_file, smr_package_file
            )
            detailed_text, _ = self._generate_detailed_package_summary(
                package_result_obj, app_check
            )

            # 生成HTML报告
            output_dir = os.path.join(os.getcwd(), "comparison_reports")
            os.makedirs(output_dir, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_path = os.path.join(output_dir, f"Package_Comparison_{timestamp}.html")

            html_report_info = self.package_comparator.generate_html_report(package_result_obj, output_path)
            return detailed_text + f"\n{html_report_info}\n"

        except Exception as e:
            return f"Package文件对比失败: {str(e)}\n"
    

    def _format_permission_change_details(self, change, result):
        """格式化权限变更详情（支持请求权限和定义权限）"""
        for diff in change.differences:
            if isinstance(diff[1], dict):
                perm_diff = diff[1]
                if not isinstance(perm_diff, dict):
                    continue
                perm_type = diff[0]
                added = perm_diff.get("added", [])
                removed = perm_diff.get("removed", [])
                field_diffs = perm_diff.get("field_diffs", [])

                result += f"  {perm_type}变更：\n"
                if added:
                    result += f"    新增权限 ({len(added)}个):\n"
                    for perm in added:
                        result += f"      + {perm}\n"
                if removed:
                    result += f"    删除权限 ({len(removed)}个):\n"
                    for perm in removed:
                        result += f"      - {perm}\n"
                if field_diffs:
                    # 按权限名分组
                    by_perm = {}
                    for pname, key, mv, sv in field_diffs:
                        if pname not in by_perm:
                            by_perm[pname] = []
                        by_perm[pname].append((key, mv, sv))
                    result += f"    权限字段变更 ({len(by_perm)}个权限):\n"
                    for pname in sorted(by_perm.keys())[:10]:
                        for key, mv, sv in by_perm[pname]:
                            result += f"      {pname}.{key}: {mv} -> {sv}\n"
                    if len(by_perm) > 10:
                        result += f"      ... 还有 {len(by_perm) - 10} 个权限有字段变更\n"
        return result

    def _generate_detailed_package_summary(self, package_result_obj, app_check=None):
        """生成详细的差异包列表（判定口径按 CheckSMR14 的应用与权限检查）"""
        summary = package_result_obj.summary
        
        result = "=" * 70 + "\n"
        result += "PACKAGE DEVICEINFO 详细差异包列表\n"
        result += "=" * 70 + "\n\n"
        
        # 统计信息
        result += "【统计概览】\n"
        result += f"  MR文件包数量: {len(package_result_obj.old_packages)}\n"
        result += f"  SMR文件包数量: {len(package_result_obj.new_packages)}\n"
        result += f"  对比包总数: {len(package_result_obj.changes)}\n\n"
        
        # 变更统计
        result += "【变更统计】\n"
        result += f"  相同: {summary.get('same', 0)} 个包\n"
        result += f"  修改: {summary.get('modified', 0)} 个包\n"
        result += f"  新增: {summary.get('added', 0)} 个包\n"
        result += f"  删除: {summary.get('removed', 0)} 个包\n\n"
        
        # 获取所有有差异的包
        modified_packages = [change for change in package_result_obj.changes 
                            if change.change_type.name != "SAME"]
        
        # 定义关注字段映射
        special_fields = {
            "最小SDK": "min_sdk",
            "目标SDK": "target_sdk",
            "共享安装包权限": "shares_install_packages_permission",
            "默认通知访问": "has_default_notification_access",
            "是否为活动管理员": "is_active_admin",
            "是否为默认无障碍服务": "is_default_accessibility_service"
        }
        
        # 定义字段显示名称
        field_display_names = {
            "apk版本号": "apk版本号",
            "最小SDK": "最小SDK",
            "目标SDK": "目标SDK",
            "共享安装包权限": "共享安装包权限",
            "默认通知访问": "通知访问更新",
            "是否为活动管理员": "活动管理员更新",
            "是否为默认无障碍服务": "无障碍服务更新"
        }
        
        # 分类新增/删除的包
        added_pkgs = [p for p in modified_packages if p.change_type.name == "ADDED"]
        removed_pkgs = [p for p in modified_packages if p.change_type.name == "REMOVED"]

        # 整体结果按 CheckSMR14 的应用与权限口径判定
        if app_check is not None:
            overall_result = app_check.status
        else:
            overall_result = STATUS_PASS

        result += "【判定口径】按 CheckSMR 应用与权限检查：\n"
        result += "  任何应用增删 → 不通过；Priv 应用权限/system_priv 实质变化 → 不通过；\n"
        result += "  普通应用修改、仅版本号或仅权限 flags 差异 → 仅提示，不影响判定。\n\n"
        result += f"【整体判定结果】: {overall_result}\n"
        if app_check is not None:
            result += (
                f"  应用增删: {len(app_check.added) + len(app_check.removed)} 个；"
                f"Priv 应用修改: {len(app_check.priv_modified)} 个；"
                f"Priv 仅版本/flags 差异(跳过): {len(app_check.priv_skip)} 个；"
                f"普通应用差异(仅提示): "
                f"{len(app_check.nonpriv_modified) + len(app_check.nonpriv_skip)} 个\n"
            )
        if overall_result == STATUS_FAIL:
            reasons = []
            if app_check is not None:
                if app_check.added:
                    reasons.append(f"新增{len(app_check.added)}个apk")
                if app_check.removed:
                    reasons.append(f"删除{len(app_check.removed)}个apk")
                if app_check.priv_modified:
                    reasons.append(f"Priv应用被修改{len(app_check.priv_modified)}个")
            result += f"  原因: {'，'.join(reasons)}\n"
        result += "\n"
        
        if not modified_packages:
            result += "✅ 所有包都相同，没有发现任何差异\n"
            result += "\n" + "=" * 70 + "\n"
            return result, overall_result
        
        # 分类处理不同的变更类型
        modified_pkgs = [p for p in modified_packages if p.change_type.name == "MODIFIED"]
        
        # 在修改的包中，进一步分类：
        # 1. 有权限变更的包（分为系统级和非系统级）
        # 2. 没有权限变更但有其他字段变更的包
        
        # 权限变更的包
        permission_changes = []
        for change in modified_pkgs:
            # 检查是否有请求权限或定义权限变更
            has_permission_change = False
            for diff in change.differences:
                if isinstance(diff[1], dict):
                    has_permission_change = True
                    break

            if has_permission_change:
                permission_changes.append(change)
        
        # 将权限变更包分为系统级和非系统级
        non_system_permission_changes = []
        system_permission_changes = []
        
        for change in permission_changes:
            old_pkg = change.old_package
            is_system = old_pkg.get("system_priv", False) if old_pkg else False
            
            if is_system:
                system_permission_changes.append(change)
            else:
                non_system_permission_changes.append(change)
        
        # 输出非系统级应用权限变更
        if non_system_permission_changes:
            result += "普通应用权限变更（仅提示，不影响判定）\n"
            for i, change in enumerate(non_system_permission_changes, 1):
                old_pkg = change.old_package
                new_pkg = change.new_package
                
                result += f"第{i}个\n"
                result += f"包名:{change.package_name}\n"
                
                # 获取版本信息
                old_version = old_pkg.get("version_name", "未知") if old_pkg else "未知"
                new_version = new_pkg.get("version_name", "未知") if new_pkg else "未知"
                if old_version != new_version:
                    result += f"apk版本号更新: {old_version} → {new_version}\n"
                else:
                    result += f"apk版本号: {old_version}\n"
                
                # 使用 diff dict 展示权限变更详情
                result = self._format_permission_change_details(change, result)
                
                # 检查是否有其他关注字段变更
                special_field_changes = []
                for diff in change.differences:
                    if diff[0] in special_fields.keys():
                        special_field_changes.append(diff)
                
                if special_field_changes:
                    result += "其他关注字段变更：\n"
                    for diff in special_field_changes:
                        field_name = diff[0]
                        if field_name in field_display_names:
                            display_name = field_display_names[field_name]
                        else:
                            display_name = field_name
                        result += f"  {display_name}: {diff[1]} → {diff[2]}\n"
                
                result += "\n"
        
        # 输出系统级应用权限变更
        if system_permission_changes:
            result += "Priv 应用权限差异（flags 差异不影响判定）\n"
            for i, change in enumerate(system_permission_changes, 1):
                old_pkg = change.old_package
                new_pkg = change.new_package
                
                result += f"第{i}个\n"
                result += f"包名:{change.package_name}\n"
                
                # 获取版本信息
                old_version = old_pkg.get("version_name", "未知") if old_pkg else "未知"
                new_version = new_pkg.get("version_name", "未知") if new_pkg else "未知"
                if old_version != new_version:
                    result += f"apk版本号: {old_version} → {new_version}\n"
                else:
                    result += f"apk版本号: {old_version}\n"
                
                # 使用 diff dict 展示权限变更详情
                result = self._format_permission_change_details(change, result)
                
                # 检查是否有其他关注字段变更
                special_field_changes = []
                for diff in change.differences:
                    if diff[0] in special_fields.keys():
                        special_field_changes.append(diff)
                
                if special_field_changes:
                    result += "其他关注字段变更：\n"
                    for diff in special_field_changes:
                        field_name = diff[0]
                        if field_name in field_display_names:
                            display_name = field_display_names[field_name]
                        else:
                            display_name = field_name
                        result += f"  {display_name}: {diff[1]} → {diff[2]}\n"
                
                result += "\n"
        
        # 没有权限变更的包
        no_permission_changes = []
        for change in modified_pkgs:
            # 检查是否有请求权限或定义权限变更
            has_permission_change = False
            for diff in change.differences:
                if isinstance(diff[1], dict):
                    has_permission_change = True
                    break

            if not has_permission_change:
                no_permission_changes.append(change)
        
        # 先处理所有修改的包，按包名分组收集所有变更
        package_changes_dict = {}
        for change in no_permission_changes:
            package_name = change.package_name
            if package_name not in package_changes_dict:
                package_changes_dict[package_name] = {
                    "change": change,
                    "old_package": change.old_package,
                    "new_package": change.new_package,
                    "differences": [],
                    "old_version": change.old_package.get("version_name", "未知") if change.old_package else "未知",
                    "new_version": change.new_package.get("version_name", "未知") if change.new_package else "未知"
                }
            
            # 收集所有差异
            for diff in change.differences:
                if diff not in package_changes_dict[package_name]["differences"]:
                    package_changes_dict[package_name]["differences"].append(diff)
        
        # 现在按类别输出
        version_only_changes = []
        special_field_changes_list = []
        other_field_changes_list = []
        
        for package_name, data in package_changes_dict.items():
            # 检查是否只有版本更新
            version_only = False
            if len(data["differences"]) == 1 and data["differences"][0][0] == "apk版本号更新":
                version_only = True
                version_only_changes.append(data)
            else:
                # 检查是否有特殊字段变更
                has_special_field = False
                special_fields_in_pkg = []
                other_fields_in_pkg = []
                
                for diff in data["differences"]:
                    if diff[0] in special_fields.keys():
                        has_special_field = True
                        special_fields_in_pkg.append(diff)
                    elif diff[0] != "apk版本号更新" and diff[0] != "安装路径":
                        other_fields_in_pkg.append(diff)
                
                if has_special_field:
                    special_field_changes_list.append({
                        "package_name": package_name,
                        "data": data,
                        "special_fields": special_fields_in_pkg,
                        "other_fields": other_fields_in_pkg
                    })
                elif other_fields_in_pkg:
                    other_field_changes_list.append({
                        "package_name": package_name,
                        "data": data,
                        "fields": other_fields_in_pkg
                    })
                else:
                    # 只有安装路径变更或其他非关注字段
                    other_field_changes_list.append({
                        "package_name": package_name,
                        "data": data,
                        "fields": data["differences"]
                    })
        
        # 输出版本名称更新
        if version_only_changes:
            result += "apk版本名称更新（仅提示）\n"
            for i, data in enumerate(version_only_changes, 1):
                old_version = data["old_version"]
                new_version = data["new_version"]
                result += f"第{i}个\n"
                result += f"包名:{data['change'].package_name}\n"
                if old_version != new_version:
                    result += f"apk版本号: {old_version} → {new_version}\n"
                else:
                    result += f"apk版本号: {old_version}\n"
                result += "\n"
        
        # 输出特殊字段更新（按字段分组）
        special_field_groups = {}
        for item in special_field_changes_list:
            for field in item["special_fields"]:
                field_name = field[0]
                if field_name not in special_field_groups:
                    special_field_groups[field_name] = []
                
                special_field_groups[field_name].append({
                    "package_name": item["package_name"],
                    "data": item["data"],
                    "old_value": field[1],
                    "new_value": field[2]
                })
        
        # 输出各个特殊字段的更新
        for field_name in special_fields.keys():
            if field_name in special_field_groups and special_field_groups[field_name]:
                display_name = field_display_names.get(field_name, field_name)
                result += f"{display_name}\n"
                
                for i, item in enumerate(special_field_groups[field_name], 1):
                    data = item["data"]
                    result += f"第{i}个\n"
                    result += f"包名:{item['package_name']}\n"
                    result += f"版本名称: {data['old_version']}\n"
                    result += f"{display_name}: {item['old_value']} → {item['new_value']}\n\n"
        
        # 输出其他字段更新（不在特殊字段列表中的）
        if other_field_changes_list:
            result += "apk有其他更新（无权限变更和关注字段变更）\n"
            
            # 按包名分组，显示每个包的所有变更
            for i, item in enumerate(other_field_changes_list, 1):
                data = item["data"]
                result += f"第{i}个\n"
                result += f"包名:{item['package_name']}\n"
                result += f"apk版本号: {data['old_version']}\n"
                
                # 显示所有字段变更
                for field in item["fields"]:
                    if field[0] != "安装路径":  # 安装路径变更单独处理
                        result += f"  {field[0]}: {field[1]} → {field[2]}\n"
                    else:
                        result += f"  安装路径更新: {field[1]} → {field[2]}\n"
                
                result += "\n"
        
        # 将新增/删除的包按系统级/非系统级分类
        added_system_pkgs = []
        added_non_system_pkgs = []
        for change in added_pkgs:
            is_system = change.new_package.get("system_priv", False) if change.new_package else False
            if is_system:
                added_system_pkgs.append(change)
            else:
                added_non_system_pkgs.append(change)

        removed_system_pkgs = []
        removed_non_system_pkgs = []
        for change in removed_pkgs:
            is_system = change.old_package.get("system_priv", False) if change.old_package else False
            if is_system:
                removed_system_pkgs.append(change)
            else:
                removed_non_system_pkgs.append(change)

        # 输出新增的包（按系统级/非系统级分类）
        if added_system_pkgs:
            result += "新增系统级apk\n"
            for i, change in enumerate(added_system_pkgs, 1):
                result += f"第{i}个\n"
                result += f"包名:{change.package_name}\n"
                if change.new_package:
                    version = change.new_package.get("version_name", "未知")
                    result += f"apk版本号: {version}\n"
                result += "\n"

        if added_non_system_pkgs:
            result += "新增非系统级apk\n"
            for i, change in enumerate(added_non_system_pkgs, 1):
                result += f"第{i}个\n"
                result += f"包名:{change.package_name}\n"
                if change.new_package:
                    version = change.new_package.get("version_name", "未知")
                    result += f"apk版本号: {version}\n"
                result += "\n"

        # 输出删除的包（按系统级/非系统级分类）
        if removed_system_pkgs:
            result += "删除系统级apk\n"
            for i, change in enumerate(removed_system_pkgs, 1):
                result += f"第{i}个\n"
                result += f"包名:{change.package_name}\n"
                if change.old_package:
                    version = change.old_package.get("version_name", "未知")
                    result += f"apk版本号: {version}\n"
                result += "\n"

        if removed_non_system_pkgs:
            result += "删除非系统级apk\n"
            for i, change in enumerate(removed_non_system_pkgs, 1):
                result += f"第{i}个\n"
                result += f"包名:{change.package_name}\n"
                if change.old_package:
                    version = change.old_package.get("version_name", "未知")
                    result += f"apk版本号: {version}\n"
                result += "\n"
        
        # 总结报告
        result += "\n" + "=" * 70 + "\n"
        result += "对比总结\n"
        result += "=" * 70 + "\n"
        result += f"对比包总数: {len(package_result_obj.changes)}\n"
        result += f"发现差异总数: {len(modified_packages)} (修改:{len(modified_pkgs)} + 新增:{len(added_pkgs)} + 删除:{len(removed_pkgs)})\n"
        
        # 详细分类统计
        result += "\n【详细分类统计】\n"
        result += f"  普通应用权限差异(仅提示): {len(non_system_permission_changes)} 个\n"
        result += f"  Priv 应用权限差异(含 flags): {len(system_permission_changes)} 个\n"
        result += f"  新增apk: {len(added_pkgs)} 个（系统级: {len(added_system_pkgs)}, 非系统级: {len(added_non_system_pkgs)}）\n"
        result += f"  删除apk: {len(removed_pkgs)} 个（系统级: {len(removed_system_pkgs)}, 非系统级: {len(removed_non_system_pkgs)}）\n"
        result += f"  apk版本号更新: {len(version_only_changes)} 个\n"
        
        # 统计各个关注字段的更新数量
        for field_name in special_fields.keys():
            if field_name in special_field_groups:
                count = len(special_field_groups[field_name])
                if count > 0:
                    display_name = field_display_names.get(field_name, field_name)
                    result += f"  {display_name}: {count} 个\n"
        
        # 统计其他字段更新
        other_fields_count = len(other_field_changes_list)
        if other_fields_count > 0:
            result += f"  其他字段更新: {other_fields_count} 个\n"
        
        if overall_result == STATUS_PASS:
            result += "✅ 应用无增删且 Priv 应用无实质修改，符合 SMR\n"
        else:
            result += "❌ 发现不允许的差异类型（应用增删或 Priv 应用被修改）\n"

        return result, overall_result