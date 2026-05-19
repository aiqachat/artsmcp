"""
ComfyUI API Plugin
支持使用多种 AI API 进行图像和视频生成
- Nano Banana: Google Nano Banana 图像生成
- Gemini Banana: Google Gemini 3 Pro 图像生成
- Gemini 3.1 Image: Google Gemini 3.1 图像生成
- Doubao Seedance: AI 视频生成
- Doubao Seedream: AI 图像生成
"""

from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path

current_dir = Path(__file__).parent

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}


def _discover_nodes(module):
    """从模块中发现可注册的 ComfyUI 节点类"""
    node_mappings = getattr(module, "NODE_CLASS_MAPPINGS", None)
    display_mappings = getattr(module, "NODE_DISPLAY_NAME_MAPPINGS", None)

    if not node_mappings:
        # 自动扫描带 RETURN_TYPES 的类
        node_mappings = {}
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__:
                continue
            if not hasattr(cls, "RETURN_TYPES"):
                continue
            node_mappings[name] = cls

    if not node_mappings:
        return None, None

    if not display_mappings:
        display_mappings = {}

    for node_name, node_cls in node_mappings.items():
        display_mappings.setdefault(node_name, getattr(node_cls, "DISPLAY_NAME", node_name))

    return node_mappings, display_mappings


# 排除的节点文件（已禁用）
_SKIP_FILES = {"video_generation_pro_node.py"}

# 动态加载所有 *_node.py 文件（参考 ComfyUI_CY_Nodes 模式）
for py_file in current_dir.glob("*_node.py"):
    if py_file.name in _SKIP_FILES:
        continue

    try:
        module_name = py_file.stem
        spec = importlib.util.spec_from_file_location(module_name, py_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        node_map, display_map = _discover_nodes(module)
        if not node_map:
            print(f"[WARN] 未在 {py_file.name} 中找到可注册的节点类")
            continue

        NODE_CLASS_MAPPINGS.update(node_map)
        NODE_DISPLAY_NAME_MAPPINGS.update(display_map)
        print(f"[OK] 成功加载节点文件: {py_file.name} ({list(node_map.keys())})")
    except Exception as exc:
        print(f"[ERR] 加载节点文件失败 {py_file.name}: {exc}")
        import traceback
        traceback.print_exc()

if NODE_CLASS_MAPPINGS:
    print(f"[INFO] comfyui_api 总共加载了 {len(NODE_CLASS_MAPPINGS)} 个自定义节点:")
    for node_name in NODE_CLASS_MAPPINGS:
        display_name = NODE_DISPLAY_NAME_MAPPINGS.get(node_name, node_name)
        print(f"   - {display_name} ({node_name})")
else:
    print("[WARN] comfyui_api 未找到任何有效的节点")

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]
