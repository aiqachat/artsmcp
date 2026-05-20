# ComfyUI AI API 插件 - 技术文档与开发规范

## 项目概述

本项目是一个 ComfyUI 插件，专注于集成多种 AI API 进行专业的图像生成。项目采用模块化设计，支持动态节点加载，提供丰富的功能特性和优秀的用户体验。

---

## 技术栈

### 核心依赖
| 库 | 版本要求 | 用途 |
|---|---|---|
| `requests` | &gt;= 2.31.0 | HTTP 请求库，用于 API 调用、图片/视频下载 |
| `Pillow` | &gt;= 10.0.0 | 图像处理库，用于图片格式转换、编码解码 |
| `numpy` | &gt;= 1.24.0 | 数组操作和图像数据处理 |
| `torch` | &gt;= 2.0.0 | PyTorch，ComfyUI 核心依赖，用于 tensor 操作 |
| `opencv-python` | &gt;= 4.8.0 | 视频处理库（视频相关功能已移除，保留用于未来扩展） |

### 标准库依赖
- `base64`, `json`, `io`, `ssl`, `urllib.parse`
- `time`, `os`, `tempfile`, `configparser`, `pathlib`
- `threading`, `concurrent.futures`, `inspect`, `importlib.util`

### ComfyUI 内置模块
- `folder_paths` - ComfyUI 路径管理
- `comfy.model_management` - ComfyUI 中断检测

---

## 项目架构

### 目录结构
```
2i2v-gemini~seed/
├── __init__.py                    # 节点动态加载入口
├── gemini_image_node.py           # Gemini Banana 节点
├── gemini_3_1_image_node.py       # Gemini 3.1 Image 节点
├── doubao_seedream_node.py        # Doubao Seedream 节点
├── requirements.txt               # 依赖说明
├── README.md                      # 用户文档
├── UPDATE.md                      # 更新日志
└── config.ini                     # 配置文件（自动生成）
```

### 节点动态加载机制

**`__init__.py` 实现的核心功能**：

1. **自动发现**：自动扫描所有 `*_node.py` 文件
2. **动态加载**：使用 `importlib.util` 动态加载模块
3. **智能识别**：
   - 优先识别 `NODE_CLASS_MAPPINGS` 和 `NODE_DISPLAY_NAME_MAPPINGS`
   - 自动识别带 `RETURN_TYPES` 的类作为节点
4. **跳过机制**：通过 `_SKIP_FILES` 集合控制禁用的节点

**关键代码模式**：
```python
# 动态加载所有 *_node.py 文件
for py_file in current_dir.glob("*_node.py"):
    if py_file.name in _SKIP_FILES:
        continue
    # ... 动态加载逻辑
```

---

## 核心特性

### 1. 并发处理与性能优化

#### 线程池并发
```python
from concurrent.futures import ThreadPoolExecutor, as_completed

with ThreadPoolExecutor(max_workers=min(len(prompts), 10)) as executor:
    futures = [executor.submit(task, ...) for ...]
    for future in as_completed(futures):
        # 处理结果
```

#### Session 连接池复用
```python
import threading
thread_local = threading.local()

def get_session():
    """获取线程本地的 Session（复用连接池）"""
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
```

### 2. 智能重试机制

**指数退避重试**：
```python
def make_api_request(url, headers, payload, timeout=120, max_retries=3, backoff=2):
    for attempt in range(1, max_retries + 1):
        try:
            # ... 请求逻辑
        except Exception as exc:
            if attempt &lt; max_retries:
                wait_time = min(backoff ** (attempt - 1), 20)  # 最多20秒
                # ... 等待后重试
```

**智能错误处理**：
- 5xx 服务器错误：可重试
- 429 限流错误：可重试
- 4xx 客户端错误：不重试（除了 429）
- 超时错误：可重试

### 3. ComfyUI 中断支持

```python
# ComfyUI 中断检测
try:
    import comfy.model_management as model_management
    COMFY_INTERRUPT_AVAILABLE = True
except ImportError:
    COMFY_INTERRUPT_AVAILABLE = False

def _check_interrupt():
    """检查 ComfyUI 中断信号"""
    if COMFY_INTERRUPT_AVAILABLE and model_management.processing_interrupted():
        raise RuntimeError("用户在 ComfyUI 中中断了操作")

def _interruptible_sleep(seconds):
    """可中断的睡眠：每0.5秒检查一次中断信号"""
    import time
    for _ in range(int(seconds * 2)):
        _check_interrupt()
        time.sleep(0.5)
```

### 4. 配置管理

**独立配置节设计**：
```python
import configparser
from pathlib import Path

CONFIG_SECTION = "Gemini-banana"  # 每个节点独立配置节
CONFIG_PATH = Path(__file__).parent / "config.ini"
CONFIG = configparser.ConfigParser()

# 自动初始化配置
if CONFIG_PATH.exists():
    CONFIG.read(CONFIG_PATH, encoding="utf-8")
else:
    CONFIG[CONFIG_SECTION] = {}
    with CONFIG_PATH.open("w", encoding="utf-8") as fp:
        CONFIG.write(fp)
```

### 5. Tensor 与图像转换

**Tensor → Base64**：
```python
def tensor_to_base64(image_tensor):
    """将 ComfyUI tensor 转换为 base64 字符串"""
    if len(image_tensor.shape) &gt; 3:
        image_tensor = image_tensor[0]
    
    array = np.clip(image_tensor.cpu().numpy() * 255.0, 0, 255).astype(np.uint8)
    pil_image = Image.fromarray(array, mode='RGB')
    
    buffered = io.BytesIO()
    pil_image.save(buffered, format="JPEG", quality=95)
    img_bytes = buffered.getvalue()
    base64_string = base64.b64encode(img_bytes).decode('utf-8')
    
    return f"data:image/jpeg;base64,{base64_string}"
```

**Base64/URL → Tensor**：
```python
def base64_to_tensor(b64_string: str):
    """将 base64 字符串转换为 tensor（支持 data URI 格式）"""
    if b64_string.startswith("data:image"):
        b64_string = b64_string.split(",", 1)[1]
    
    img_bytes = base64.b64decode(b64_string)
    pil_image = Image.open(io.BytesIO(img_bytes)).convert('RGB')
    numpy_image = np.array(pil_image).astype(np.float32) / 255.0
    tensor = torch.from_numpy(numpy_image)
    return tensor
```

### 6. 批量生成功能

**分行提示词模式**：
```python
def _prepare_prompts(self, prompt: str, enable_multiline: bool, concurrent_requests: int):
    """准备提示词列表"""
    prompts = []
    if enable_multiline:
        # 按行分割提示词
        prompts = [line.strip() for line in prompt.split('\n') if line.strip()]
    else:
        # 根据并发数重复提示词
        prompts = [prompt] * concurrent_requests
    return prompts
```

**单端口批次输出**：
```python
# 所有图片合并为一个批次 tensor
batch_tensor = torch.stack(image_tensors, dim=0)
return (batch_tensor,)
```

**尺寸归一化**：
```python
def _normalize_tensor_size(tensors):
    """归一化 tensor 尺寸，避免尺寸不一致导致 stack 崩溃"""
    if len(set((t.shape[0], t.shape[1]) for t in tensors)) == 1:
        return tensors
    
    min_h = min(t.shape[0] for t in tensors)
    min_w = min(t.shape[1] for t in tensors)
    
    normalized = []
    for tensor in tensors:
        h, w, c = tensor.shape
        start_h = (h - min_h) // 2
        start_w = (w - min_w) // 2
        cropped = tensor[start_h:start_h+min_h, start_w:start_w+min_w, :]
        normalized.append(cropped)
    
    return normalized
```

---

## 节点开发规范

### 节点类结构模板

```python
class MyNode:
    """节点描述"""
    DISPLAY_NAME = "my-node-display-name"  # 节点显示名称
    
    def __init__(self):
        self.verbose = False
    
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "参数名": ("类型", {"default": ..., ...}),
            },
            "optional": {
                "可选参数": ("类型", {...}),
            }
        }
    
    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("输出名称",)
    FUNCTION = "main_function"
    CATEGORY = "artsmcp"  # 统一分类
    OUTPUT_NODE = False
    
    @classmethod
    def IS_CHANGED(cls, **kwargs):
        """强制每次都重新执行（外部 API 请求）"""
        import time
        return time.time()
    
    def log(self, message, level="INFO"):
        """统一日志输出（支持分级）"""
        if level == "DEBUG" and not self.verbose:
            return
        print(message)
    
    def main_function(self, **kwargs):
        """主执行函数"""
        # 实现逻辑
        pass
```

### 参数命名规范

| 规范 | 示例 |
|---|---|
| **中文参数名** | `提示词`, `API密钥`, `宽高比` |
| **布尔参数** | `启用分行提示词`, `匹配参考尺寸`, `详细日志` |
| **数字参数** | `超时秒数`, `最大重试次数`, `并发请求数` |
| **默认值合理** | 提供有意义的默认值 |

### 常量定义规范

```python
# 分类
CATEGORY = "artsmcp"

# 配置节
CONFIG_SECTION = "MyNode"

# 模型映射
MODEL_MAP = {
    "model-name-1": "model-name-1",
    "model-name-2": "model-name-2",
}

# 尺寸映射
IMAGE_SIZE_MAP = {
    "1:1": "1:1",
    "16:9": "16:9",
}
```

---

## 用户体验优化

### 1. 详细的日志输出

```python
def make_api_request(url, headers, payload, timeout=120, ...):
    print(f"\n{'='*60}")
    print(f"[DEBUG] 开始 API 请求")
    print(f"[DEBUG] 目标URL: {url}")
    print(f"[DEBUG] 超时设置: {timeout}秒")
    print(f"{'='*60}\n")
    
    # ... 请求逻辑
    
    print(f"[SUCCESS] ✅ 请求成功！")
```

### 2. 错误处理与提示

```python
except Exception as e:
    print(f"\n[ERROR] ❌ 请求失败")
    print(f"[ERROR] 错误类型: {type(e).__name__}")
    print(f"[ERROR] 错误详情: {e}")
    print(f"\n[TIPS] 💡 建议:")
    print(f"[TIPS]    1. 检查网络连接")
    print(f"[TIPS]    2. 确认 API 密钥是否有效")
```

### 3. 参数默认值与配置持久化

```python
"API密钥": ("STRING", {
    "default": CONFIG.get(CONFIG_SECTION, "api_key", fallback=""),
}),
"API地址": ("STRING", {
    "default": CONFIG.get(CONFIG_SECTION, "api_url", fallback="https://api.example.com/"),
}),
```

---

## 开发规则与最佳实践

### 代码组织

1. **每个节点独立文件**：`*_node.py` 命名规范
2. **功能模块化**：辅助函数与节点类分离
3. **配置独立管理**：每个节点使用独立的配置节

### 错误处理

1. **总是检查中断**：在关键步骤调用 `_check_interrupt()`
2. **优雅降级**：单个任务失败不影响其他任务
3. **详细日志**：记录完整的错误信息和上下文

### 性能优化

1. **连接池复用**：使用线程本地 Session
2. **并发处理**：合理使用 ThreadPoolExecutor
3. **资源清理**：确保 response 及时关闭

### 文档与注释

1. **函数级注释**：每个函数都有 docstring
2. **中文注释**：代码注释使用中文
3. **文档更新**：功能变更时同步更新 README 和 UPDATE

---

## 版本历史

### v3.0.0 (2026-05-20)
- ✨ 项目精简与专注化重构
- 📦 移除视频生成节点（Doubao Seedance）
- 📦 移除 Nano Banana 节点
- 🆕 为 Gemini 3.1 Image 新增 gemini-3-pro-image-preview 模型支持
- 📝 完善项目文档

---

## 相关文档

- [README.md](README.md) - 用户使用文档
- [UPDATE.md](UPDATE.md) - 版本更新日志
- [requirements.txt](requirements.txt) - 依赖说明

