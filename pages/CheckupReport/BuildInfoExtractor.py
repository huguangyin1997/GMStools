"""从test_result.xml的<Build>节点提取Kernel版本与Release (SDK)信息"""
import re
import xml.etree.ElementTree as ET


def build_info_from_attrs(attrs):
    """从<Build>节点属性构造信息字典。

    Returns:
        {
            "kernel": device_kernel_info完整字符串，无则None,
            "release_sdk": Release (SDK)显示值，如 '15 (35)' / '16 (36.0)'
                          （SDK优先build_version_sdk_full，回退build_version_sdk），无则None,
        }
    """
    kernel = (attrs.get("device_kernel_info") or "").strip() or None
    release = (attrs.get("build_version_release") or "").strip()
    sdk = (attrs.get("build_version_sdk_full") or "").strip() \
        or (attrs.get("build_version_sdk") or "").strip()

    release_sdk = f"{release} ({sdk})" if release and sdk else None

    return {
        "kernel": kernel,
        "release_sdk": release_sdk,
    }


def extract_build_info(xml_path):
    """从test_result.xml中提取Kernel/Release (SDK)信息，文件或属性缺失时值为None。

    <Build>节点位于报告头部，先只读取文件头部做匹配，
    避免解析超大的test_result.xml（CTS报告可达数百MB）。
    """
    head_size = 1024 * 1024
    try:
        with open(xml_path, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(head_size)
    except OSError:
        return build_info_from_attrs({})

    build_match = re.search(r'<Build\b[^>]*>', head)
    if build_match:
        attrs = {
            name: value
            for name, _, value in re.findall(
                r'([\w:.-]+)=(["\'])(.*?)\2', build_match.group(0), re.DOTALL
            )
        }
        return build_info_from_attrs(attrs)

    # <Build>不在文件头部时回退到流式解析（正常情况下不会走到这里）
    try:
        iterator = ET.iterparse(xml_path, events=("end",))
    except Exception:
        return build_info_from_attrs({})
    try:
        for _, elem in iterator:
            if elem.tag == "Build":
                return build_info_from_attrs(dict(elem.attrib))
    except ET.ParseError:
        pass
    finally:
        iterator.close()
    return build_info_from_attrs({})
