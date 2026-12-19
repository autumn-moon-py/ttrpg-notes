import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
MEDIA = DATA / "media"
CHUNKS = DATA / "chunks"
MODELS = DATA / "models"
DB = DATA / "db" / "ttrpg.db"

for _p in (MEDIA, CHUNKS, MODELS, DB.parent):
    _p.mkdir(parents=True, exist_ok=True)

# 模型缓存落在项目盘，避免占满系统盘
os.environ.setdefault("HF_HOME", str(MODELS))
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


def _load_env_file(name: str) -> None:
    path = DATA / name
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file("hf.env")


def _dir_env(key: str, default_rel: str) -> Path:
    path = Path(os.environ.get(key, default_rel))
    return path if path.is_absolute() else ROOT / path


# 语音转写：Qwen3-ASR + 强制对齐
QWEN3_ASR_DIR = _dir_env("QWEN3_ASR_DIR", "data/models/Qwen3-ASR-1.7B")
QWEN3_ALIGNER_DIR = _dir_env("QWEN3_ALIGNER_DIR", "data/models/Qwen3-ForcedAligner-0.6B")
QWEN3_DEVICE = os.environ.get("QWEN3_DEVICE", "cuda:0")
# 2080 Ti 是 Turing 架构，不支持原生 bf16，默认用 fp16
QWEN3_DTYPE = os.environ.get("QWEN3_DTYPE", "float16")
# 是否把当前词表的专名作为上下文传给 ASR 模型
ASR_USE_TERMS = os.environ.get("ASR_USE_TERMS", "1").strip().lower() not in ("0", "false", "no")

# 在线说话人声纹聚类
SPEAKER_THRESHOLD = float(os.environ.get("SPEAKER_THRESHOLD", "0.25"))
SPEAKER_MAX = int(os.environ.get("SPEAKER_MAX", "8"))
SPEAKER_THREADS = int(os.environ.get("SPEAKER_THREADS", "4"))
# 已知本场人数时填具体值（如 5），0 表示按轮廓系数自动估计
SPEAKER_COUNT = int(os.environ.get("SPEAKER_COUNT", "0"))
# 实时链路默认使用的命名声纹档案（如“失乐园-第一车”），空则在线聚类
SPEAKER_PROFILE = os.environ.get("SPEAKER_PROFILE", "")


def asr_model_name() -> str:
    """用于区分转写结果版本（clip_key 后缀）。"""
    return QWEN3_ASR_DIR.name


def asr_runtime() -> str:
    return f"{QWEN3_ASR_DIR} / {QWEN3_DEVICE} / {QWEN3_DTYPE}"


# 实时模式下静音多久后补写当前未满的窗口（秒）
LIVE_IDLE_FLUSH = float(os.environ.get("LIVE_IDLE_FLUSH", "120"))


def _setup_cuda_dlls() -> None:
    """把 pip 安装的 CUDA 运行库目录加入 DLL 搜索路径，避免依赖系统 CUDA。"""
    try:
        import nvidia
    except ImportError:
        return
    dirs = []
    for base in getattr(nvidia, "__path__", []):
        for bin_dir in Path(base).glob("*/bin"):
            dirs.append(str(bin_dir))
            try:
                os.add_dll_directory(str(bin_dir))
            except (AttributeError, OSError):
                pass
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])


_setup_cuda_dlls()
