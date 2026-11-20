"""Lazy local OCR; importing the plugin never loads models or native engines."""

import asyncio
import logging
import sys
import threading
from pathlib import Path

from .recruitment import tags_from_ocr
from .schemas.arknights.recruitment import RecruitmentPool


logger = logging.getLogger("astrbot")


class RecruitmentOCR:
    def __init__(self):
        self._engine = None
        self._thread_lock = threading.Lock()
        self._semaphore = asyncio.Semaphore(1)

    def _read(self, path: str) -> list[tuple[str, float]]:
        # The thread lock also protects the engine if an async caller is cancelled
        # while its worker is still running.
        with self._thread_lock:
            try:
                import numpy as np
                from PIL import Image, ImageOps, UnidentifiedImageError
                from rapidocr import RapidOCR
                # Check the selected inference backend before loading any models.
                import onnxruntime  # noqa: F401
            except ModuleNotFoundError as exc:
                logger.exception("公招 OCR 缺少模块 %s；AstrBot Python：%s", exc.name, sys.executable)
                raise ValueError(
                    f"本地 OCR 缺少模块 {exc.name or '未知模块'}。请在 AstrBot 实际使用的 Python 环境"
                    "安装插件 requirements.txt 后重启；也可直接输入 /公招识别 高资 群攻 防护。"
                ) from exc
            except (ImportError, OSError) as exc:
                logger.exception("公招 OCR 依赖加载失败；AstrBot Python：%s", sys.executable)
                raise ValueError(
                    "本地 OCR 依赖加载失败，请查看 AstrBot 日志中的具体导入错误，检查本地运行库和依赖版本；"
                    "也可直接输入 /公招识别 高资 群攻 防护。"
                ) from exc
            try:
                with Image.open(Path(path)) as source:
                    if source.width * source.height > 40_000_000:
                        raise ValueError("图片尺寸过大，请裁剪公招 TAG 区域后重试。")
                    image = ImageOps.exif_transpose(source).convert("RGB")
                    image.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
                    # RapidOCR's ndarray input is BGR, unlike a Pillow RGB image.
                    pixels = np.ascontiguousarray(np.asarray(image)[:, :, ::-1])
            except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                raise ValueError("无法读取截图，请发送 PNG 或 JPEG 公招截图。") from exc
            try:
                if self._engine is None:
                    self._engine = RapidOCR()
                output = self._engine(pixels)
                texts = output.txts
                scores = output.scores
                if texts is None or scores is None:
                    return []
                return [(str(text), float(score)) for text, score in zip(texts, scores)]
            except Exception as exc:
                logger.exception("公招 OCR 初始化或推理失败；AstrBot Python：%s", sys.executable)
                raise ValueError("本地 OCR 识别失败，具体原因已记录到 AstrBot 日志；也可直接输入 /公招识别 TAG1 TAG2。") from exc

    async def recognize(self, path: str, pool: RecruitmentPool) -> tuple[str, ...]:
        async with self._semaphore:
            lines = await asyncio.to_thread(self._read, path)
        return tags_from_ocr(lines, pool)


recruitment_ocr = RecruitmentOCR()
