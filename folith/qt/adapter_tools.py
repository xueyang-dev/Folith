"""OCR catalogues, provider/vision/connection probes, and desktop identity helpers.

Pure mechanical extraction from ``folith/qt/adapter.py`` (no Qt imports,
verbatim function bodies); re-exported from ``folith.qt.adapter`` under their
original names.
"""
from __future__ import annotations

import os

import core
from folith.desktop import paths as desktop_paths

from .engine_config import EngineConfig


#: 界面标签 -> 核心认识的 OCR 模式取值。
#: 核心只接受 auto / force / off；此前对话框直接写 "always"/"never"，核心把它们
#: **静默归一成 auto**——选"从不识别"的扫描件照样被 OCR（与用户明确要求相反），
#: 选"总是识别"也不会强制识别。
OCR_MODE_CHOICES = (("自动判断", "auto"),
                    ("总是识别（强制 OCR）", "force"),
                    ("从不识别（仅用文本层）", "off"))


#: 本机 OCR 的扫描精度（只对本机识别有效；视觉理解固定 150 DPI）。
OCR_QUALITY_CHOICES = (("标准 · 220 DPI", "standard"),
                       ("高质量 · 300 DPI", "high"),
                       ("历史/难认扫描 · 350 DPI", "historical"))


#: 「自动判断」在配置里用空串表示（核心按文档自动判断语言）。
OCR_LANGUAGE_AUTO = "自动判断"


def ocr_language_choices() -> list[tuple[str, str]]:
    """(界面标签, 配置值) 列表，直接来自核心的 OCR 语言注册表。

    此前对话框手写了 6 个原始代码（`chi_sim` 之类），既与核心那份 30 项注册表
    重复，又把大多数语言藏起来、还用代码当标签。这里改为从核心生成：
    `自动判断`（配置值空串）+ 注册表里每一项的 label/engine_code。
    """
    choices: list[tuple[str, str]] = [(OCR_LANGUAGE_AUTO, "")]
    for option in core.ocr_language_options():
        label = str(option.get("label") or option.get("value") or "").strip()
        value = str(option.get("value") or "").strip()
        if label and value:
            choices.append((label, value))
    return choices


def normalize_ocr_mode(value: str) -> str:
    """把任意历史值/标签归一成核心认识的模式（未知值回退 auto）。"""
    return core.normalize_ocr_mode(value)


def ocr_mode_label(value: str) -> str:
    """模式取值 -> 界面标签（历史值先归一）。"""
    normalized = normalize_ocr_mode(value)
    for label, mode in OCR_MODE_CHOICES:
        if mode == normalized:
            return label
    return OCR_MODE_CHOICES[0][0]


def ocr_status() -> dict:
    """Report the OCR engine and the three Beta languages honestly."""
    try:
        return {"report": core.ocr_backend_report(),
                "languages": core.installed_ocr_languages()}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def provider_models(provider: str, api_key: str,
                    base_url: str = "") -> tuple[bool, list[str], str, dict[str, list[str]]]:
    """模型目录 + 服务商声明过的输入模态（未声明的模型不在 dict 里 = 未知）。"""
    try:
        return core.fetch_provider_models(provider, api_key, base_url or None)
    except Exception as exc:
        return False, [], f"{type(exc).__name__}: {exc}", {}


def test_vision_model(provider: str, api_key: str, model: str,
                      base_url: str = "") -> tuple[bool, str]:
    """「测试视觉」：用户点按钮才发的一次小图请求（core.test_provider_vision）。"""
    try:
        return core.test_provider_vision(provider, api_key, model, base_url or None)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def test_connection(config: EngineConfig) -> tuple[bool, str]:
    problem = config.connection_problem()
    if problem:
        return False, problem
    try:
        return core.test_provider(config.provider, config.api_key, config.model,
                                  config.translator_base_url() or None)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def app_identity() -> dict:
    return {
        "app_version": desktop_paths.app_version(),
        "build_id": desktop_paths.build_id(),
        "frozen": desktop_paths.is_frozen(),
        "data_dir": str(desktop_paths.resolve_paths().data_dir),
        "log_dir": str(desktop_paths.resolve_paths().log_dir),
        "python": os.sys.version.split()[0],
        "platform": os.sys.platform,
    }


__all__ = [
    "OCR_LANGUAGE_AUTO",
    "OCR_MODE_CHOICES",
    "OCR_QUALITY_CHOICES",
    "app_identity",
    "normalize_ocr_mode",
    "ocr_language_choices",
    "ocr_mode_label",
    "ocr_status",
    "provider_models",
    "test_connection",
    "test_vision_model",
]
