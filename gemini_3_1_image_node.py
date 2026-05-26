import base64
import configparser
import io
import json
import time
import threading
import re
from pathlib import Path
from typing import List, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import requests
import torch
import urllib3
from PIL import Image, ImageOps

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ComfyUI 中断检测
try:
    import comfy.model_management as model_management
    COMFY_INTERRUPT_AVAILABLE = True
except ImportError:
    COMFY_INTERRUPT_AVAILABLE = False
    print("[WARN] comfy.model_management not available, interrupt detection disabled")

# 线程本地存储,用于 Session 复用
thread_local = threading.local()

CATEGORY = "artsmcp"
CONFIG_SECTION = "Gemini31"  # 独立配置节
CONFIG_PATH = Path(__file__).parent / "config.ini"
CONFIG = configparser.ConfigParser()
if CONFIG_PATH.exists():
    CONFIG.read(CONFIG_PATH, encoding="utf-8")
else:
    CONFIG[CONFIG_SECTION] = {}  # 使用独立配置节
    with CONFIG_PATH.open("w", encoding="utf-8") as fp:
        CONFIG.write(fp)

# 图像尺寸映射
IMAGE_SIZE_MAP = {
    "1:1": "1:1",
    "2:3": "2:3",
    "3:2": "3:2",
    "3:4": "3:4",
    "4:3": "4:3",
    "4:5": "4:5",
    "5:4": "5:4",
    "9:16": "9:16",
    "16:9": "16:9",
    "21:9": "21:9",
    "1:4": "1:4",
    "4:1": "4:1",
    "1:8": "1:8",
    "8:1": "8:1",
}

# 模型映射
MODEL_MAP = {
    "gemini-3.1-flash-image-preview": "gemini-3.1-flash-image-preview",
    "gemini-3-pro-image-preview": "gemini-3-pro-image-preview",
}

RESOLUTION_MAP = {
    "4K": "4K",
    "2K": "2K",
    "1K": "1K",
    "0.5K": "0.5K",
}


def tensor_to_base64(image_tensor):
    """将 ComfyUI tensor 转换为 base64 字符串"""
    if len(image_tensor.shape) > 3:
        image_tensor = image_tensor[0]
    
    array = np.clip(image_tensor.cpu().numpy() * 255.0, 0, 255).astype(np.uint8)
    pil_image = Image.fromarray(array, mode='RGB')
    
    buffered = io.BytesIO()
    pil_image.save(buffered, format="JPEG", quality=95)
    img_bytes = buffered.getvalue()
    base64_string = base64.b64encode(img_bytes).decode('utf-8')
    
    return f"data:image/jpeg;base64,{base64_string}"


def base64_to_tensor(base64_string: str):
    """将 base64 字符串转换为 ComfyUI tensor"""
    try:
        img_data = base64.b64decode(base64_string)
        pil_image = Image.open(io.BytesIO(img_data)).convert('RGB')
        print(f"[DEBUG] 解析 base64 图片成功, 尺寸: {pil_image.size}")
        
        numpy_image = np.array(pil_image).astype(np.float32) / 255.0
        tensor = torch.from_numpy(numpy_image)
        
        print(f"[SUCCESS] ✅ Base64 转换成功! Tensor shape: {tensor.shape}")
        return tensor
        
    except Exception as e:
        print(f"[ERROR] ❌ Base64 转换失败: {type(e).__name__}")
        print(f"[ERROR] 错误详情: {e}")
        return None


def get_session():
    """获取线程本地的 Session"""
    if not hasattr(thread_local, "session"):
        session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=10,
            pool_maxsize=10,
            max_retries=0
        )
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        thread_local.session = session
    
    return thread_local.session



def make_api_request(url: str, headers: dict, payload: dict, timeout: int = 120, max_retries: int = 3, backoff: int = 2):
    """发送 API 请求"""
    import time
    
    print(f"\n{'='*60}")
    print(f"[DEBUG] 开始 API 请求")
    print(f"[DEBUG] 目标URL: {url}")
    print(f"[DEBUG] 超时设置: {timeout}秒")
    print(f"[DEBUG] 最大重试: {max_retries}次")
    print(f"[DEBUG] 请求体大小: {len(json.dumps(payload))} 字节")
    print(f"{'='*60}\n")
    
    last_error = None
    response = None
    
    for attempt in range(1, max_retries + 1):
        try:
            print(f"[DEBUG] >>> 第 {attempt}/{max_retries} 次请求开始 <<<")
            request_start_time = time.time()
            
            # 检查中断信号(在重试前)
            if COMFY_INTERRUPT_AVAILABLE and model_management.processing_interrupted():
                error_msg = "用户在 ComfyUI 中中断了请求"
                print(f"\n{'='*60}")
                print(f"❌ {error_msg}")
                print(f"{'='*60}\n")
                raise RuntimeError(error_msg)
            
            if response is not None:
                response.close()
                response = None
            
            if attempt > 1:
                wait_time = min(backoff ** (attempt - 1), 20)
                print(f"[DEBUG] 重试等待: {wait_time} 秒...")
                # 分段等待,每0.5秒检查一次中断
                for i in range(int(wait_time * 2)):
                    if COMFY_INTERRUPT_AVAILABLE and model_management.processing_interrupted():
                        error_msg = "用户在 ComfyUI 中中断了请求"
                        print(f"\n{'='*60}")
                        print(f"❌ {error_msg}")
                        print(f"{'='*60}\n")
                        raise RuntimeError(error_msg)
                    time.sleep(0.5)
                print(f"[DEBUG] 等待完成,继续重试")
            
            print(f"[DEBUG] 正在建立连接...")
            session = get_session()
            
            print(f"[DEBUG] 正在发送 POST 请求...")
            print(f"[DEBUG] 等待服务器响应 (最长 {timeout} 秒)...")
            
            response = session.post(
                url,
                headers=headers,
                json=payload,
                timeout=timeout,
                verify=False
            )
            
            request_duration = time.time() - request_start_time
            print(f"[DEBUG] 收到响应! 耗时: {request_duration:.2f} 秒")
            print(f"[DEBUG] HTTP 状态码: {response.status_code}")
            print(f"[DEBUG] 响应头: {dict(response.headers)}")
            print(f"[DEBUG] 响应大小: {len(response.content)} 字节")
            
            response.raise_for_status()
            
            print(f"[DEBUG] 正在解析 JSON 响应...")
            result = response.json()
            print(f"[DEBUG] JSON 解析成功!")
            print(f"[DEBUG] 响应结构: {list(result.keys())}")
            print(f"[SUCCESS] ✅ 请求成功! 总耗时: {request_duration:.2f} 秒")
            
            response.close()
            return result
            
        except Exception as exc:
            last_error = exc
            request_duration = time.time() - request_start_time if 'request_start_time' in locals() else 0
            
            print(f"\n[ERROR] ❌ 请求失败 (尝试 {attempt}/{max_retries})")
            print(f"[ERROR] 错误类型: {type(exc).__name__}")
            print(f"[ERROR] 错误详情: {exc}")
            print(f"[ERROR] 失败耗时: {request_duration:.2f} 秒")
            
            if hasattr(exc, "response") and exc.response is not None:
                try:
                    error_body = exc.response.json()
                    print(f"[ERROR] 服务器返回: {json.dumps(error_body, ensure_ascii=False)}")
                except:
                    error_text = exc.response.text[:500]
                    print(f"[ERROR] 服务器响应文本: {error_text}")
            
            # 判断是否是超时错误
            if "timed out" in str(exc).lower() or "timeout" in str(exc).lower():
                print(f"[ERROR] 🕐 检测到超时错误!")
                print(f"[ERROR] 当前超时设置: {timeout} 秒")
                print(f"[ERROR] 实际等待时间: {request_duration:.2f} 秒")
                print(f"[TIPS] 💡 建议:")
                print(f"[TIPS]    1. 增加'超时秒数'参数 (当前 {timeout}秒 → 建议 10-30秒)")
                print(f"[TIPS]    2. 检查网络连接是否稳定")
                print(f"[TIPS]    3. 确认 API 服务器是否响应正常")
            
            if hasattr(exc, "response") and exc.response is not None:
                status_code = exc.response.status_code
                if 400 <= status_code < 500 and status_code != 429:
                    print(f"[ERROR] 客户端错误 ({status_code})，不进行重试")
                    if response:
                        response.close()
                    raise
        
        finally:
            try:
                if response is not None:
                    response.close()
            except Exception as e:
                pass
    
    print(f"\n{'='*60}")
    print(f"[ERROR] ❌ 请求最终失败，已重试 {max_retries} 次")
    print(f"{'='*60}\n")
    if last_error:
        raise last_error
    raise RuntimeError("未知请求失败")



class Gemini31ImageNode:
    """Gemini 3.1 图片生成节点 - 支持异步轮询创建"""
    DISPLAY_NAME = "artsmcp-gemini-31"
    
    def __init__(self):
        self.verbose = False
    
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "提示词": ("STRING", {
                    "multiline": True,
                    "default": "请为黑客帝国设计一张高品质的3D海报...",
                    "display": "input"
                }),
                "API密钥": ("STRING", {
                    "multiline": False,
                    "default": CONFIG.get(CONFIG_SECTION, "api_key", fallback="")
                }),
                "生成API地址": ("STRING", {
                    "multiline": False,
                    "default": CONFIG.get(CONFIG_SECTION, "api_url", fallback="https://ai.artsapi.com/")
                }),
                "模型": (list(MODEL_MAP.keys()), {
                    "default": list(MODEL_MAP.keys())[0]
                }),
                "宽高比": (list(IMAGE_SIZE_MAP.keys()), {
                    "default": "1:1"
                }),
                "分辨率": (list(RESOLUTION_MAP.keys()), {
                    "default": "4K"
                }),
                "超时秒数": ("INT", {
                    "default": 120,
                    "min": 10,
                    "max": 600,
                    "step": 10
                }),
                "最大重试次数": ("INT", {
                    "default": 3,
                    "min": 1,
                    "max": 10,
                    "step": 1
                }),
                "并发请求数": ("INT", {
                    "default": 1,
                    "min": 1,
                    "max": 10,
                    "step": 1
                }),
                "启用分行提示词": ("BOOLEAN", {
                    "default": False
                }),
            },
            "optional": {
                "参考图片1": ("IMAGE", {}),
                "参考图片2": ("IMAGE", {}),
                "参考图片3": ("IMAGE", {}),
                "参考图片4": ("IMAGE", {}),
                "参考图片5": ("IMAGE", {}),
                "参考图片6": ("IMAGE", {}),
                "参考图片7": ("IMAGE", {}),
                "参考图片8": ("IMAGE", {}),
                "参考图片9": ("IMAGE", {}),
                "参考图片10": ("IMAGE", {}),
                "参考图片11": ("IMAGE", {}),
                "参考图片12": ("IMAGE", {}),
                "参考图片13": ("IMAGE", {}),
                "参考图片14": ("IMAGE", {}),
            }
        }
    
    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("图片",)
    FUNCTION = "generate_image"
    CATEGORY = CATEGORY
    OUTPUT_NODE = False  # 标明这不是输出节点
    
    @classmethod
    def IS_CHANGED(cls, **kwargs):
        """强制每次都重新执行,不使用缓存(因为是外部API请求)"""
        import time
        return time.time()
    
    def _prepare_prompts(self, prompt: str, enable_multiline: bool, concurrent_requests: int):
        """准备提示词列表"""
        prompts = []
        if enable_multiline:
            prompts = [line.strip() for line in prompt.split('\n') if line.strip()]
            print("\n" + "="*60)
            print("[Gemini-3.1] 启用分行提示词模式")
            print(f"  - 拆分后提示词数量: {len(prompts)}")
            print(f"  - 每行并发请求数: {concurrent_requests}")
            print(f"  - 总任务数: {len(prompts)} 行 × {concurrent_requests} 并发 = {len(prompts) * concurrent_requests} 张图")
            for idx, p in enumerate(prompts, 1):
                print(f"  - 提示词{idx}: {p[:50]}...")
            print("="*60 + "\n")
        else:
            prompts = [prompt]
            print("\n" + "="*60)
            print("[Gemini-3.1] 完整提示词模式")
            print(f"  - 提示词: {prompt[:50]}...")
            print(f"  - 并发请求数: {concurrent_requests}")
            print(f"  - 总任务数: {concurrent_requests} 张图")
            print("="*60 + "\n")
        return prompts
    
    def _build_request_tasks(self, prompts, image_parts, aspect_ratio, image_size, concurrent_requests):
        """构建请求任务列表"""
        request_tasks = []
        for prompt_idx, current_prompt in enumerate(prompts, 1):
            # 构建 contents(parts)
            parts = [{"text": current_prompt}]
            parts.extend(image_parts)
            
            payload = {
                "contents": [{
                    "parts": parts
                }],
                "generationConfig": {
                    "imageConfig": {
                        "aspectRatio": aspect_ratio,
                        "imageSize": image_size
                    }
                }
            }
            
            # 每个提示词发送 concurrent_requests 次
            for i in range(concurrent_requests):
                request_tasks.append({
                    "task_id": (prompt_idx - 1) * concurrent_requests + i + 1,
                    "prompt": current_prompt,
                    "payload": payload
                })
            
            self.log(f"[DEBUG] 任务 {prompt_idx} - 提示词: {current_prompt[:50]}...", "DEBUG")
        
        return request_tasks
    
    def _send_requests(self, request_tasks, api_url, headers, timeout, max_retries):
        """并发发送所有请求"""
        print(f"\n{'='*60}")
        print(f"[INFO] 开始并发发送请求...")
        print(f"[INFO] 提示词数量: {len(set([t['prompt'] for t in request_tasks]))}")
        print(f"[INFO] 总任务数: {len(request_tasks)}")
        print(f"{'='*60}\n")
        
        def send_single_request(task):
            task_id = task["task_id"]
            task_prompt = task["prompt"]
            task_payload = task["payload"]
            
            print(f"\n[INFO] ▶ 任务 {task_id} 开始请求: {task_prompt[:30]}...")
            
            try:
                result = make_api_request(api_url, headers, task_payload, timeout, max_retries, 2)
                print(f"[SUCCESS] ✅ 任务 {task_id} 请求成功")
                return {
                    "task_id": task_id,
                    "prompt": task_prompt,
                    "result": result,
                    "success": True
                }
            except Exception as e:
                print(f"[ERROR] ❌ 任务 {task_id} 请求失败: {e}")
                return {
                    "task_id": task_id,
                    "prompt": task_prompt,
                    "error": str(e),
                    "success": False
                }
        
        all_results = []
        max_workers = min(len(request_tasks), 10)
        print(f"\n[INFO] 使用线程池并发执行，最大并发数: {max_workers}")
        
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_task = {executor.submit(send_single_request, task): task for task in request_tasks}
            
            for future in as_completed(future_to_task):
                if COMFY_INTERRUPT_AVAILABLE and model_management.processing_interrupted():
                    print(f"\n[INFO] 用户中断，正在取消剩余请求...")
                    for f in future_to_task:
                        f.cancel()
                    raise RuntimeError("用户在 ComfyUI 中中断了操作")
                task_result = future.result()
                all_results.append(task_result)
        
        print(f"\n{'='*60}")
        print(f"[INFO] 所有请求已完成！")
        print(f"[INFO] 成功: {sum(1 for r in all_results if r['success'])} 个")
        print(f"[INFO] 失败: {sum(1 for r in all_results if not r['success'])} 个")
        print(f"{'='*60}\n")
        
        all_results.sort(key=lambda x: x["task_id"])
        return all_results
    
    def _parse_results(self, all_results):
        """解析所有API响应,收集所有图片"""
        print(f"\n{'='*60}")
        print(f"[INFO] 开始统一解析响应并收集图片...")
        print(f"{'='*60}\n")
        
        all_image_tensors = []
        
        for task_result in all_results:
            if not task_result["success"]:
                print(f"[WARN] ⚠ 跳过失败的任务 {task_result['task_id']}: {task_result.get('error', 'Unknown')}")
                continue
            
            result = task_result["result"]
            task_id = task_result["task_id"]
            task_prompt = task_result["prompt"]
            
            self.log(f"\n[INFO] 解析任务 {task_id} 的响应 - 提示词: {task_prompt[:30]}...", "DEBUG")
            self.log(f"[DEBUG] 响应包含的键: {list(result.keys())}", "DEBUG")
            
            # 解析响应中的图片
            if "candidates" not in result or not result["candidates"]:
                print(f"[WARN] ⚠ 任务 {task_id} 响应中未找到 candidates")
                continue
            
            candidate = result["candidates"][0]
            content = candidate.get("content", {})
            parts = content.get("parts", [])
            
            print(f"[INFO] 任务 {task_id} 收到 {len(parts)} 个 parts")
            task_image_count_before = len(all_image_tensors)
            
            # 查找包含 inlineData 的 parts
            for i, part in enumerate(parts):
                # 检查中断
                if COMFY_INTERRUPT_AVAILABLE and model_management.processing_interrupted():
                    error_msg = "用户在 ComfyUI 中中断了请求"
                    print(f"\n{'='*60}")
                    print(f"❌ {error_msg}")
                    print(f"{'='*60}\n")
                    raise RuntimeError(error_msg)
                
                if "inlineData" in part:
                    inline_data = part["inlineData"]
                    mime_type = inline_data.get("mimeType", "unknown")
                    base64_data = inline_data.get("data", "")
                    
                    print(f"[INFO] 发现图片数据 (part {i}), MIME 类型: {mime_type}")
                    
                    if base64_data:
                        tensor = base64_to_tensor(base64_data)
                        if tensor is not None:
                            all_image_tensors.append(tensor)
                            print(f"[INFO] ✅ 任务 {task_id} 成功解析 1 张图片")
                elif "text" in part:
                    text = part["text"]
                    print(f"[DEBUG] Part {i} 包含文本: {text[:100]}...")
                    
                    # 解析markdown格式的base64图片 ![image](base64数据)
                    markdown_img_pattern = r'!\[.*?\]\((data:image/.*?;base64,.*?)\)'
                    matches = re.findall(markdown_img_pattern, text)
                    
                    for match in matches:
                        print(f"[INFO] 发现markdown格式图片数据")
                        if match:
                            # 提取base64部分（去掉data:image/xxx;base64,前缀）
                            base64_data = match.split(',')[1] if ',' in match else match
                            tensor = base64_to_tensor(base64_data)
                            if tensor is not None:
                                all_image_tensors.append(tensor)
                                print(f"[INFO] ✅ 任务 {task_id} 成功解析markdown格式图片 1 张")
            
            # 记录该任务解析到的图片数量
            task_image_count_after = len(all_image_tensors)
            task_image_count = task_image_count_after - task_image_count_before
            print(f"[INFO] 任务 {task_id} 总共解析到 {task_image_count} 张图片")
        
        if not all_image_tensors:
            raise RuntimeError(f"所有任务已完成,但未找到任何图片数据")
        
        print(f"[INFO] ✅ 所有任务成功解析 {len(all_image_tensors)} 张图片")
        return all_image_tensors
    
    def log(self, message, level="INFO"):
        """统一日志输出 (支持分级)"""
        if level == "DEBUG" and not self.verbose:
            return  # DEBUG 日志只在 verbose 模式下打印
        print(message)
    
    def generate_image(self, 提示词, API密钥, 生成API地址, 模型, 宽高比,
                       分辨率, 超时秒数, 最大重试次数, 并发请求数,
                       启用分行提示词,
                       参考图片1=None, 参考图片2=None, 参考图片3=None, 参考图片4=None,
                       参考图片5=None, 参考图片6=None, 参考图片7=None, 参考图片8=None,
                       参考图片9=None, 参考图片10=None, 参考图片11=None, 参考图片12=None,
                       参考图片13=None, 参考图片14=None):
        # 设置 verbose 标志
        self.verbose = False
        
        # 重命名变量以便内部使用
        prompt = 提示词
        api_key = API密钥
        base_url = 生成API地址
        model = 模型
        aspect_ratio = 宽高比
        image_size = 分辨率
        timeout = 超时秒数
        max_retries = 最大重试次数
        concurrent_requests = 并发请求数
        enable_multiline = 启用分行提示词
        
        # 保存配置
        config_writer = configparser.ConfigParser()
        if CONFIG_PATH.exists():
            config_writer.read(CONFIG_PATH, encoding="utf-8")
        
        if not config_writer.has_section(CONFIG_SECTION):
            config_writer.add_section(CONFIG_SECTION)
        
        if api_key.strip():
            config_writer.set(CONFIG_SECTION, "api_key", api_key.strip())
        if base_url.strip():
            config_writer.set(CONFIG_SECTION, "api_url", base_url.strip())
            
        with CONFIG_PATH.open("w", encoding="utf-8") as fp:
            config_writer.write(fp)
            
        # 准备 API URL，自动补全 v1beta 路径
        base_url = base_url.rstrip('/')
        model_name = MODEL_MAP[model]
        
        # 检查是否已经包含 v1beta 路径
        if "/v1beta" not in base_url:
            base_url = f"{base_url}/v1beta"
            
        api_url = f"{base_url}/models/{model_name}:generateContent"
            
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "Apifox/1.0.0 (https://apifox.com)"
        }
        
        # 处理参考图片 (支持多图) - 这些图片会被所有提示词共享
        ref_images = [
            参考图片1, 参考图片2, 参考图片3, 参考图片4,
            参考图片5, 参考图片6, 参考图片7, 参考图片8,
            参考图片9, 参考图片10, 参考图片11, 参考图片12,
            参考图片13, 参考图片14
        ]
        
        valid_refs = [img for img in ref_images if img is not None]
        image_parts = []
        
        if valid_refs:
            for img in valid_refs:
                # 将 tensor 转换为 base64(去除 data:image/jpeg;base64, 前缀)
                b64_with_prefix = tensor_to_base64(img)
                b64_data = b64_with_prefix.split(",", 1)[1]  # 去掉前缀
                image_parts.append({
                    "inlineData": {
                        "mimeType": "image/jpeg",
                        "data": b64_data
                    }
                })
            print(f"[INFO] 接收到 {len(valid_refs)} 张有效参考图，已添加到 parts。")
        else:
            print("[INFO] 本次生成没有传入参考图 (文生图模式)。")
        
        try:
            # 步骤1: 准备提示词
            prompts = self._prepare_prompts(prompt, enable_multiline, concurrent_requests)
            
            # 步骤2: 构建请求任务
            request_tasks = self._build_request_tasks(
                prompts, image_parts, IMAGE_SIZE_MAP[aspect_ratio], RESOLUTION_MAP[image_size], concurrent_requests
            )
            
            # 步骤3: 并发发送请求
            all_results = self._send_requests(request_tasks, api_url, headers, timeout, max_retries)
            
            # 步骤4: 解析响应收集图片
            image_tensors = self._parse_results(all_results)
            print(f"[DEBUG] 解析完成后收集到的图片总数: {len(image_tensors)}")
                
            # 步骤5: 尺寸统一
            tensor_shapes = [(t.shape[0], t.shape[1]) for t in image_tensors]
            print(f"[DEBUG] 各图片尺寸: {tensor_shapes}")
            if len(set(tensor_shapes)) > 1:
                min_h = min([s[0] for s in tensor_shapes])
                min_w = min([s[1] for s in tensor_shapes])
                print(f"[DEBUG] 统一裁剪到尺寸: {min_h}x{min_w}")
                normalized = []
                for t in image_tensors:
                    h, w, c = t.shape
                    start_h = (h - min_h) // 2
                    start_w = (w - min_w) // 2
                    normalized.append(t[start_h:start_h+min_h, start_w:start_w+min_w, :])
                image_tensors = normalized
            print(f"[DEBUG] 尺寸统一后图片总数: {len(image_tensors)}")
                
            # 将所有图片合并为一个批次 tensor [N, H, W, C]
            batch_tensor = torch.stack(image_tensors, dim=0)
            
            print(f"[INFO] ✅ 节点执行完毕，返回{len(image_tensors)}张图片作为一个批次")
            return (batch_tensor,)
            
        except Exception as e:
            print(f"[ERROR] 节点执行异常: {e}")
            import traceback
            traceback.print_exc()
            raise

# 供 __init__.py 导出使用
NODE_CLASS_MAPPINGS = {
    "Gemini31ImageNode": Gemini31ImageNode,
    "artsmcp-gemini-3.1": Gemini31ImageNode,
    "Gemini31Node": Gemini31ImageNode,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "Gemini31ImageNode": "artsmcp-gemini-3.1",
    "artsmcp-gemini-3.1": "artsmcp-gemini-3.1",
    "Gemini31Node": "artsmcp-gemini-3.1",
}
