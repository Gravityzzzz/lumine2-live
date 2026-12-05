"""HUD numbers the client needs but the model reads visually.

Only the HP bar for now:  it is how "should I go heal?" becomes a number the
client can log instead of something we eyeball in screenshots.

Geometry, measured on a 1920x1080 window (kept as fractions so it survives a
window resize):  the bar runs x 809..1133, y 1005..1015.

Caveat that shapes the API: the "18204 / 41951" text is drawn ON TOP of the
bar, starting at x~903.  So the bright-green run can only be trusted left of
that point, i.e. up to ~94 px = ~29% of the bar.  That is fine for the only
question we ask it -- "is HP low enough to go heal?" -- and we return the raw
pixel length so callers can see when the reading saturated.
"""

import numpy as np

# x0, y0, x1, y1 as fractions of the frame
BAR = (0.4215, 0.9306, 0.5901, 0.9407)
TEXT_X0 = 0.4703          # where the HP numbers start; green right of this is untrusted
LOW_PX = 88               # ~27% HP; must stay below the 94 px saturation ceiling


def _band(frame, box):
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = box
    xa = max(0, int(round(x0 * w)))
    xb = min(w, int(round(x1 * w)))
    ya = max(0, int(round(y0 * h)))
    yb = min(h, int(round(y1 * h)))
    if xb - xa < 4 or yb - ya < 2:
        return None, xa, xb
    return frame[ya:yb, xa:xb], xa, xb


def hp_green_px(frame, box=BAR):
    """Length of the bright-green HP run, in pixels, measured only where it is
    trustworthy.  Returns None when the frame or the band is unusable.

    Saturation: HP above ~29% clamps to the text boundary.  Compare against
    ``hp_bar_px()`` to know the scale, and treat the value as exact only when
    it is below ``TEXT_X0 - BAR[0]`` of the bar.
    """
    if frame is None:
        return None
    band, xa, xb = _band(frame, box)
    if band is None:
        return None
    b = band[:, :, 0].astype(np.int16)
    g = band[:, :, 1].astype(np.int16)
    r = band[:, :, 2].astype(np.int16)
    green = ((g > 130) & (g > b + 45) & (g > r + 20))
    need = max(2, green.shape[0] // 2)
    col = green.sum(axis=0) >= need
    w = frame.shape[1]
    limit = max(1, min(col.size, int(round(TEXT_X0 * w)) - xa))
    run = 0
    for v in col[:limit]:
        if not v:
            break
        run += 1
    return int(run)


def hp_bar_px(frame, box=BAR):
    """Full bar width in pixels, for turning hp_green_px into a fraction."""
    if frame is None:
        return None
    w = frame.shape[1]
    return int(round((box[2] - box[0]) * w))


def is_low(frame, box=BAR, low_px=LOW_PX):
    """True only when a *present* green run is short.

    ``hp_green_px`` returns 0 when the bar simply is not there -- a loading
    screen, an open menu, or a domain HUD drawn in another palette. That means
    "unknown", never "dead": treating 0 as low HP would let any UI screen look
    like a medical emergency.
    """
    px = hp_green_px(frame, box)
    return bool(px is not None and 0 < px < low_px)


def hp_state(frame, box=BAR, low_px=LOW_PX) -> str:
    """'ok' | 'low' | 'unknown' -- telemetry that must not cry wolf."""
    px = hp_green_px(frame, box)
    if px is None or px <= 0:
        return "unknown"
    return "low" if px < low_px else "ok"
