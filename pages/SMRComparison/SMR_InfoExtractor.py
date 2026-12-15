# SMR_InfoExtractor.py
import os
import re
from datetime import datetime
from .SMR_FileUtils import SMR_FileUtils

class SMR_InfoExtractor:
    """SMR信息提取器，专门负责从文件中提取各种信息"""

    def __init__(self, file_utils=None):
        self.file_utils = file_utils or SMR_FileUtils()
        self._walk_cache = {}  # directory -> {".html": [...], "genericdeviceinfo...": [...], ...}

    def _get_dir_files(self, directory):
        """Walk directory once and cache categorized file lists."""
        if directory in self._walk_cache:
            return self._walk_cache[directory]

        categorized = {
            "html": [],
            "json": [],
            "test_result_xml": [],
            "genericdeviceinfo": [],
            "vintfdeviceinfo": [],
            "propertydeviceinfo": [],
            "mainlinedeviceinfo": [],
            "vbmetadeviceinfo": [],
        }
        for root, dirs, files in os.walk(directory):
            for f in files:
                low = f.lower()
                fp = os.path.join(root, f)
                if low.endswith('.json'):
                    categorized["json"].append(fp)
                if low.endswith('.html'):
                    categorized["html"].append(fp)
                elif low == 'test_result.xml':
                    categorized["test_result_xml"].append(fp)
                elif low == 'genericdeviceinfo.deviceinfo.json':
                    categorized["genericdeviceinfo"].append(fp)
                elif low == 'vintfdeviceinfo.deviceinfo.json':
                    categorized["vintfdeviceinfo"].append(fp)
                elif low == 'propertydeviceinfo.deviceinfo.json':
                    categorized["propertydeviceinfo"].append(fp)
                elif low == 'mainlinedeviceinfo.deviceinfo.json':
                    categorized["mainlinedeviceinfo"].append(fp)
                elif low == 'vbmetadeviceinfo.deviceinfo.json':
                    categorized["vbmetadeviceinfo"].append(fp)

        self._walk_cache[directory] = categorized
        return categorized

    def find_deviceinfo_file(self, directory, category):
        """按类别返回层级最浅的 deviceinfo JSON 路径；未找到返回 None。

        category 取 _get_dir_files 中的键，如 "vintfdeviceinfo"、
        "propertydeviceinfo"。
        """
        files = self._get_dir_files(directory).get(category, [])
        if not files:
            return None
        return sorted(files, key=lambda x: (x.count(os.sep), x))[0]

    def find_deviceinfo_by_keyword(self, directory, keyword):
        """按文件名关键词查找 JSON（与 CheckSMR14 的匹配方式一致）。

        在目录下递归查找文件名包含 keyword 的 .json 文件，返回层级最浅的一个；
        未找到返回 None。
        """
        keyword = keyword.lower()
        files = [
            fp
            for fp in self._get_dir_files(directory).get("json", [])
            if keyword in os.path.basename(fp).lower()
        ]
        if not files:
            return None
        return sorted(files, key=lambda x: (x.count(os.sep), x))[0]

    def extract_fingerprint_from_html(self, directory):
        """从HTML报告中提取Fingerprint"""
        fingerprint = "未找到"

        html_files = self._get_dir_files(directory)["html"][:]
        
        # 按常见报告文件名排序，优先检查标准报告
        html_files.sort(key=lambda x: (
            0 if 'test_result' in x.lower() else
            1 if 'compatibility' in x.lower() else
            2 if 'gts' in x.lower() else
            3 if 'cts' in x.lower() else 4
        ))
        
        # 从HTML文件中提取Fingerprint
        for html_file in html_files:
            try:
                with open(html_file, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                    
                    # 精确匹配格式: <td class="rowtitle">Fingerprint</td><td>指纹值</td>
                    pattern = r'<td[^>]*class="rowtitle"[^>]*>Fingerprint</td>\s*<td[^>]*>([^<]+)</td>'
                    match = re.search(pattern, content, re.IGNORECASE)
                    
                    if match:
                        fingerprint = match.group(1).strip()
                        return fingerprint
                    
                    # 尝试其他可能的格式
                    alternative_patterns = [
                        r'Fingerprint.*?</td>\s*<td[^>]*>([^<]+)</td>',
                        r'<td[^>]*>Fingerprint</td>\s*<td[^>]*>([^<]+)</td>',
                    ]
                    
                    for pattern in alternative_patterns:
                        match = re.search(pattern, content, re.IGNORECASE | re.DOTALL)
                        if match:
                            fingerprint = match.group(1).strip()
                            return fingerprint
            
            except Exception as e:
                print(f"读取HTML文件 {html_file} 时出错: {e}")
        
        return fingerprint

    def extract_kernel_version(self, directory):
        """从test_result.xml的<Build>节点中提取Kernel版本(device_kernel_info)"""
        for xml_file in self._sorted_test_result_files(directory):
            try:
                attrs = self._read_build_attrs_from_test_result(
                    xml_file, ("device_kernel_info",)
                )
                info = attrs.get("device_kernel_info")
                if info:
                    return info
            except Exception as e:
                print(f"读取test_result.xml {xml_file} 时出错: {e}")

        return "未找到"

    def extract_release_sdk(self, directory):
        """从test_result.xml的<Build>节点中提取Release (SDK)，格式如 '15 (35)' / '16 (36.0)'

        SDK部分优先使用build_version_sdk_full（报告中的显示值），
        该属性不存在时回退到build_version_sdk。
        """
        for xml_file in self._sorted_test_result_files(directory):
            try:
                attrs = self._read_build_attrs_from_test_result(
                    xml_file,
                    ("build_version_release", "build_version_sdk_full", "build_version_sdk"),
                )
                release = attrs.get("build_version_release")
                sdk = attrs.get("build_version_sdk_full") or attrs.get("build_version_sdk")
                if release and sdk:
                    return f"{release} ({sdk})"
            except Exception as e:
                print(f"读取test_result.xml {xml_file} 时出错: {e}")

        return "未找到"

    def _sorted_test_result_files(self, directory):
        """按层级从浅到深返回test_result.xml路径（优先VBA报告根目录/Full Test顶层报告）"""
        xml_files = self._get_dir_files(directory)["test_result_xml"][:]
        xml_files.sort(key=lambda x: (x.count(os.sep), x))
        return xml_files

    @staticmethod
    def _read_build_attrs_from_test_result(xml_file, attr_names):
        """解析test_result.xml，返回<Build>节点中指定属性的值字典，缺失属性为None。

        <Build>节点位于报告头部，先只读取文件头部做匹配，
        避免解析超大的test_result.xml（CTS报告可达数百MB）。
        """
        head_size = 1024 * 1024
        try:
            with open(xml_file, 'r', encoding='utf-8', errors='ignore') as f:
                head = f.read(head_size)
        except OSError:
            return {}

        build_match = re.search(r'<Build\b[^>]*>', head)
        if build_match:
            attrs = {
                name: value
                for name, _, value in re.findall(
                    r'([\w:.-]+)=(["\'])(.*?)\2', build_match.group(0), re.DOTALL
                )
            }
            return {
                name: (attrs.get(name) or "").strip() or None
                for name in attr_names
            }
        if len(head) < head_size:
            # 整个文件已读完，确实没有<Build>节点
            return {}

        # 头部未找到时回退到流式解析（正常情况下不会走到这里）
        import xml.etree.ElementTree as ET

        iterator = ET.iterparse(xml_file, events=("end",))
        try:
            for _, elem in iterator:
                if elem.tag == "Build":
                    return {
                        name: (elem.get(name) or "").strip() or None
                        for name in attr_names
                    }
        except ET.ParseError:
            return {}
        finally:
            iterator.close()
        return {}

    def extract_generic_info(self, directory):
        """从目录中提取GenericDeviceInfo.deviceinfo.json中的信息"""
        generic_info = {
            "build_fingerprint": "未找到",
            "build_version_base_os": "未找到"
        }

        json_files = self._get_dir_files(directory)["genericdeviceinfo"]
        
        if json_files:
            # 通常只有一个，取第一个
            json_file = json_files[0]
            try:
                data = self.file_utils.read_json_file(json_file)
                if data:
                    generic_info["build_fingerprint"] = data.get("build_fingerprint", "未找到")
                    generic_info["build_version_base_os"] = data.get("build_version_base_os", "未找到")
            except Exception as e:
                print(f"读取GenericDeviceInfo文件 {json_file} 时出错: {e}")
        
        return generic_info
    
    def extract_security_patch(self, directory):
        """从目录中提取安全补丁日期"""
        security_patch = "未找到"

        html_files = self._get_dir_files(directory)["html"][:]
        
        # 按常见报告文件名排序，优先检查标准报告
        html_files.sort(key=lambda x: (
            0 if 'test_result' in x.lower() else
            1 if 'compatibility' in x.lower() else
            2 if 'gts' in x.lower() else
            3 if 'cts' in x.lower() else 4
        ))
        
        # 从HTML文件中提取安全补丁日期
        for html_file in html_files:
            try:
                with open(html_file, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                    
                    # 精确匹配格式: <td class="rowtitle">Security Patch</td><td>日期</td>
                    pattern = r'<td[^>]*class="rowtitle"[^>]*>Security Patch</td>\s*<td[^>]*>([^<]+)</td>'
                    match = re.search(pattern, content, re.IGNORECASE)
                    
                    if match:
                        security_patch = match.group(1).strip()
                        # 验证日期格式是否为YYYY-MM-DD
                        date_pattern = r'^\d{4}-\d{2}-\d{2}$'
                        if re.match(date_pattern, security_patch):
                            return security_patch
                        else:
                            print(f"警告: 提取的安全补丁日期格式不正确: {security_patch}")
                            return security_patch
                    
                    # 尝试其他可能的格式
                    alternative_patterns = [
                        r'Security Patch.*?</td>\s*<td[^>]*>([^<]+)</td>',
                        r'Security.*?Patch.*?</td>\s*<td[^>]*>([^<]+)</td>',
                        r'<td[^>]*>Security Patch</td>\s*<td[^>]*>([^<]+)</td>',
                    ]
                    
                    for pattern in alternative_patterns:
                        match = re.search(pattern, content, re.IGNORECASE | re.DOTALL)
                        if match:
                            security_patch = match.group(1).strip()
                            date_pattern = r'^\d{4}-\d{2}-\d{2}$'
                            if re.match(date_pattern, security_patch):
                                return security_patch
                            else:
                                print(f"警告: 提取的安全补丁日期格式不正确: {security_patch}")
                                return security_patch
            
            except Exception as e:
                print(f"读取HTML文件 {html_file} 时出错: {e}")
        
        return security_patch
    
    def extract_gms_version(self, directory):
        """从PropertyDeviceInfo.deviceinfo.json中提取GMS版本"""
        gms_version = "未找到"

        json_files = self._get_dir_files(directory)["propertydeviceinfo"]
        
        if json_files:
            # 通常只有一个，取第一个
            json_file = json_files[0]
            try:
                data = self.file_utils.read_json_file(json_file)
                if data and "ro_property" in data:
                    for prop in data["ro_property"]:
                        if prop.get("name") == "ro.com.google.gmsversion":
                            gms_version = prop.get("value", "未找到")
                            break
            except Exception as e:
                print(f"读取PropertyDeviceInfo文件 {json_file} 时出错: {e}")
        
        return gms_version
    
    def extract_mainline_version(self, directory):
        """从MainlineDeviceInfo.deviceinfo.json中提取Mainline版本信息"""
        mainline_info = {
            "type": "unknown",
            "version": "未找到",
            "module_name": "未找到"
        }

        json_files = self._get_dir_files(directory)["mainlinedeviceinfo"]
        
        if json_files:
            # 通常只有一个，取第一个
            json_file = json_files[0]
            try:
                data = self.file_utils.read_json_file(json_file)
                if data and "mainline_modules" in data:
                    # 首先查找GO版本
                    go_found = False
                    for module in data["mainline_modules"]:
                        module_name = module.get("mainline_module_name", "")
                        
                        # 检查是否是GO版本
                        if "com.google.mainline.go.primary" in module_name:
                            mainline_info["type"] = "GO"
                            mainline_info["version"] = module.get("mainline_module_version_name", "未找到")
                            mainline_info["module_name"] = module_name
                            go_found = True
                            break
                    
                    # 如果没有找到GO版本，查找non-GO版本
                    if not go_found:
                        for module in data["mainline_modules"]:
                            module_name = module.get("mainline_module_name", "")
                            
                            # 检查是否是non-GO版本
                            if "com.google.android.modulemetadata" in module_name:
                                mainline_info["type"] = "non-GO"
                                mainline_info["version"] = module.get("mainline_module_version_name", "未找到")
                                mainline_info["module_name"] = module_name
                                break
            except Exception as e:
                print(f"读取MainlineDeviceInfo文件 {json_file} 时出错: {e}")
        
        return mainline_info

    def extract_vbmeta_info(self, directory):
        """从VbmetaDeviceInfo.deviceinfo.json中提取vbmeta分区信息"""
        vbmeta_info = {
            "found": False,
            "images": [],
            "image_names": [],
            "raw_data": None,
            "file_path": None,
        }

        json_files = self._get_dir_files(directory)["vbmetadeviceinfo"]

        if json_files:
            json_file = json_files[0]
            vbmeta_info["file_path"] = json_file
            try:
                data = self.file_utils.read_json_file(json_file)
                if data:
                    vbmeta_info["found"] = True
                    vbmeta_info["raw_data"] = data
                    images = (data.get("images", None)
                              or data.get("partitions", None)
                              or data.get("vbmeta_images", None)
                              or [])
                    vbmeta_info["images"] = images
                    vbmeta_info["image_names"] = [
                        img.get("name", img.get("partition_name", "unknown"))
                        for img in images
                    ]
            except Exception as e:
                print(f"读取VbmetaDeviceInfo文件 {json_file} 时出错: {e}")

        return vbmeta_info

    def analyze_report_files(self, report_name, directory, prefix, security_patch, extra_info):
        """分析单个报告目录的文件"""
        result = f"{report_name}分析:\n"
        result += "-" * 30 + "\n"
        
        # 显示安全补丁日期
        result += f"安全补丁日期: {security_patch}\n"

        # 显示Kernel版本（来自test_result.xml）
        result += f"Kernel版本: {self.extract_kernel_version(directory)}\n"

        # 显示内核 os_release（来自VintfDeviceInfo，CheckSMR14 判定依据）
        vintf_file = self.find_deviceinfo_file(directory, "vintfdeviceinfo")
        os_release = "未找到"
        if vintf_file:
            vintf_data = self.file_utils.read_json_file(vintf_file)
            if isinstance(vintf_data, dict):
                os_release = vintf_data.get("os_release", "未找到")
        result += f"Kernel os_release: {os_release}\n"

        # 显示Release (SDK)（来自test_result.xml）
        result += f"Release (SDK): {self.extract_release_sdk(directory)}\n"
        
        # 根据报告类型显示不同信息
        if prefix == "MR":
            # MR报告显示从HTML提取的Fingerprint
            result += f"Fingerprint (从HTML提取): {extra_info}\n"
        else:
            # SMR报告显示GenericDeviceInfo信息
            if extra_info["build_fingerprint"] != "未找到":
                result += f"Build Fingerprint: {extra_info['build_fingerprint']}\n"
            
            if extra_info["build_version_base_os"] != "未找到":
                result += f"Build Version Base OS: {extra_info['build_version_base_os']}\n"
            else:
                result += "Build Version Base OS: 未找到 (SMR应该有此值)\n"
        
        # 查找JSON文件
        feature_file, package_file = self.file_utils.find_json_files_in_directory(directory)
        
        # 记录文件信息
        if feature_file:
            result += f"Feature文件位置: {feature_file}\n"
            result += f"Feature文件大小: {os.path.getsize(feature_file)} bytes\n"
        else:
            result += "未找到 FeatureDeviceInfo.deviceinfo.json 文件\n"
        
        if package_file:
            result += f"Package文件位置: {package_file}\n"
            result += f"Package文件大小: {os.path.getsize(package_file)} bytes\n"
        else:
            result += "未找到 PackageDeviceInfo.deviceinfo.json 文件\n"
        
        result += "\n" + "=" * 50 + "\n\n"
        
        return result