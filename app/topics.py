"""研究主题与中英检索术语，供离线与在线检索共用。"""
import re

TOPICS = {
    "眼底": r"眼底|视网膜|糖网|fundus|retin(?:a|opathy)|ophthalm",
    "图像修复": r"图像(?:修复|复原|恢复|增强)|多退化|去噪|去模糊|超分辨|restoration|enhancement|denoising|deblurring|super.resolution",
    "医学图像": r"医学(?:图像|影像)|medical imag|magnetic resonance|超声|光学相干|断层扫描|radiolog|ultrasound|\b(?:oct|mri|ct)\b",
}
TERMS = {
    "眼底": ("fundus",), "视网膜": ("retinal", "retina"), "糖网": ("diabetic retinopathy",),
    "糖尿病视网膜病变": ("diabetic retinopathy",), "图像修复": ("restoration",),
    "恢复": ("restoration",), "修复": ("restoration",), "普查": ("screening",),
    "复原": ("restoration",), "退化": ("degradation",), "低照度": ("low-light",),
    "增强": ("enhancement",), "伪影": ("artifact",), "去噪": ("denoising",),
    "质量评价": ("quality assessment",), "病灶": ("lesion",), "血管": ("vessel",),
    "分割": ("segmentation",), "筛查": ("screening",), "频率": ("frequency",),
    "提示": ("prompt",), "域适应": ("domain adaptation",), "可判读": ("gradability",),
}


def infer_topics(*fields: str) -> list[str]:
    text = " ".join(value or "" for value in fields)
    topics = [name for name, pattern in TOPICS.items() if re.search(pattern, text, re.I)]
    if "眼底" in topics and "医学图像" not in topics:
        topics.append("医学图像")
    return topics


def search_aliases(query: str) -> list[str]:
    return list(dict.fromkeys(alias for term, aliases in TERMS.items() if term in query for alias in aliases))
