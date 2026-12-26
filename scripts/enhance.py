"""HD clean-up for thumbnail frames: gentle denoise, AI 4x upscale (FSRCNN), local contrast,
sharpen. Archive frames are usually 480-720p and grainy; this makes them crisp at 1280x720
(or 1080x1920) without changing what is in the picture. Any problem -> plain Pillow image.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import get_logger  # noqa: E402

log = get_logger("enhance")
_SR = None  # cached super-resolution network


def _super_res():
    global _SR
    if _SR is None:
        import cv2

        sr = cv2.dnn_superres.DnnSuperResImpl_create()
        sr.readModel(str(config.SR_MODEL_FILE))
        sr.setModel("fsrcnn", 4)
        _SR = sr
    return _SR


def hd_frame(path: Path, target: tuple[int, int]):
    """PIL RGB image of `path`, cleaned up and upscaled enough to fill `target` sharply."""
    from PIL import Image

    try:
        import cv2
        import numpy as np

        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("unreadable image")
        h, w = img.shape[:2]
        # cover-fit scale the frame will need; upscale with the network when it would be blurry
        need = max(target[0] / w, target[1] / h) * config.THUMB_ZOOM_HEADROOM
        # 1) gentle denoise: removes film grain / compression blocks, keeps faces natural
        img = cv2.fastNlMeansDenoisingColored(img, None, 4, 4, 7, 21)
        if need > 1.15 and max(w, h) <= 1600:
            if max(w, h) * 4 > 4000:  # keep memory sane: shrink so the 4x result is ~4000 px
                s = 1000 / max(w, h)
                img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
            img = _super_res().upsample(img)
        # 2) local contrast on luminance only (no colour shifts)
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        l = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8)).apply(l)
        img = cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)
        # 3) unsharp mask
        blur = cv2.GaussianBlur(img, (0, 0), 2.0)
        img = cv2.addWeighted(img, 1.3, blur, -0.3, 0)
        out = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
        log.info("HD frame: %dx%d -> %dx%d", w, h, *out.size)
        return out
    except Exception as exc:  # noqa: BLE001 - never block the thumbnail
        log.warning("HD enhance skipped (%s); using the plain frame", str(exc)[:120])
        return Image.open(path).convert("RGB")


def cutout(img):
    """RGBA cut-out of the main person in `img` (PIL), or None when the mask looks unreliable
    (grainy archival frames can confuse the segmenter; a bad cut-out looks worse than none)."""
    try:
        import numpy as np
        from rembg import new_session, remove

        session = new_session(config.CUTOUT_MODEL)
        rgba = remove(img.convert("RGB"), session=session, post_process_mask=True)
        alpha = np.asarray(rgba.split()[3]) > 128
        share = alpha.mean()
        if not (0.06 <= share <= 0.70):
            log.info("Cut-out rejected: subject covers %.0f%% of the frame", share * 100)
            return None
        import cv2

        n, _, stats, _ = cv2.connectedComponentsWithStats(alpha.astype("uint8"))
        big = sum(1 for s in stats[1:] if s[cv2.CC_STAT_AREA] > alpha.size * 0.01)
        if big > 3:
            log.info("Cut-out rejected: %d separate pieces", big)
            return None
        log.info("Cut-out ok: subject covers %.0f%% of the frame", share * 100)
        return rgba
    except Exception as exc:  # noqa: BLE001
        log.warning("Cut-out skipped: %s", str(exc)[:150])
        return None
