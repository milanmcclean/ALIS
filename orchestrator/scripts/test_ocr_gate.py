"""Proof that OCR output from a page with nothing on it never reaches the index. Run with ./build.sh."""
from __future__ import annotations

import io
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from app.parser.ocr_quality import assess_text, page_is_noise, quiet_share  # noqa: E402
from app.parser.vision import BlindPage, NemotronParseVisionFallback  # noqa: E402

PASSED: list[str] = []
W, H = 1700, 1100


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def png(image) -> bytes:
    out = io.BytesIO()
    image.convert("RGB").save(out, "PNG")
    return out.getvalue()


rng = random.Random(7)


def noise():
    return Image.frombytes("L", (W, H), rng.randbytes(W * H))


def scan(lines=30, marks=0):
    """A page like a real scan: paper grain, lines of text, some ink along the drawing's borders."""
    image = Image.new("L", (W, H), 245)
    d = ImageDraw.Draw(image)
    for i in range(lines):
        d.text((90, 60 + i * 30), f"NOTE {i}: FLASHING WRAPS 6 INCHES UP THE CURB, SEE DETAIL {i}/A2.1", fill=20)
    d.rectangle((40, 40, W - 40, H - 40), outline=0, width=4)
    for _ in range(marks):
        x, y = rng.randrange(W), rng.randrange(H)
        d.line((x, y, x + rng.randrange(-300, 300), y + rng.randrange(-300, 300)), fill=30, width=2)
    return image


class Ocr(NemotronParseVisionFallback):
    """The real page flow, with the model's reply supplied."""

    def __init__(self, cfg, lines):
        super().__init__(cfg)
        self.lines, self.calls = lines, 0

    def _parse_crop(self, png_bytes):
        self.calls += 1
        return [{"class": "Text", "bbox": [0, 0, 1, 1], "text": t} for t in self.lines]


# --- the page ---
for name, image in (("pure noise", noise()), ("grey blur", noise().filter(ImageFilter.GaussianBlur(2))),
                    ("speckle", noise().point(lambda x: 0 if x < 8 else 255))):
    check(f"{name} is noise, at {quiet_share(image):.2f} quiet", page_is_noise(png(image)))
check("a text scan isn't", not page_is_noise(png(scan())), str(quiet_share(scan())))
check("a sparse drawing isn't", not page_is_noise(png(scan(lines=3))))
check("a busy drawing isn't", not page_is_noise(png(scan(marks=400))), str(quiet_share(scan(marks=400))))

# --- what the model said ---
INVENTED = "\\begin{tabular}{ccccc}\n & & & & \\\\\n年份 & 1970年 & 2003年 & 204年 & 205年\\\\\n我们设备 & 1860年 & 206年 & 207年 & 208年\\\\\n\\end{tabular}"
v = assess_text(INVENTED)
check("the table the model invented on noise is refused", not v.ok and "script" in v.reason, v.reason)
v = assess_text("& \\\\ " * 300)
check("a page of empty table rows is refused", not v.ok and "markup" in v.reason, v.reason)
v = assess_text("<x_0.541><y_0.9875>12<x_0.3799><y_0.9875>12 <class_Picture> " * 40)
check("model tokens repeating a number are refused", not v.ok, v.reason)
v = assess_text("94\'-10 1/2\"")
check("a real page holding one dimension passes", v.ok, v.reason)
v = assess_text("____________. (106.1)")
check("a real page holding a code reference passes", v.ok, v.reason)
v = assess_text("SHEET NOTES\n1. VERIFY ALL DIMENSIONS.\n2. FLASHING WRAPS 6 INCHES UP THE CURB.")
check("ordinary notes pass unchanged", v.ok and v.text.startswith("SHEET NOTES") and "6 INCHES" in v.text, v.text)
v = assess_text("\\begin{tabular}{cc}\n**PROJECT** & **NUMBER**\\\\\nDRAIN 30 & 6751\\\\\n\\end{tabular}\nMAIN LEVEL PLAN")
check("a real table keeps its rows", v.ok and "DRAIN 30 & 6751" in v.text, v.text)
v = assess_text("REAL NOTE 7\n" + "& \\\\ " * 300)
check("real text survives, without the runaway rows", v.ok and v.text.startswith("REAL NOTE 7") and len(v.text) < 60, repr(v.text[:80]))
v = assess_text("<x_0.5><y_0.9>ROOF PLAN<class_Picture>")
check("model tokens are removed from what gets indexed", v.ok and "<" not in v.text and "ROOF PLAN" in v.text, v.text)
v = assess_text("Année détaillée: façade à côté du bâtiment")
check("accented Latin isn't a foreign script", v.ok, v.reason)
v = assess_text("平面图 屋顶", max_foreign=1.0)
check("a deployment that reads other scripts can say so", v.ok, v.reason)

# --- together, through the page flow ---
CFG = {"parse_endpoint": "http://stand-in"}
ocr = Ocr(CFG, ["FLASHING NOTE"])
r = ocr.read_blind_page(BlindPage(page_number=1, image_png=png(noise())))
check("a noise page isn't sent to the model at all", not r.resolved and ocr.calls == 0 and "noise" in r.note, r.note)
ocr = Ocr(CFG, [INVENTED])
r = ocr.read_blind_page(BlindPage(page_number=1, image_png=png(scan(lines=2))))
check("an invented reading of a real-looking page is unread, not indexed", not r.resolved and r.ocr_text in ("", None)
      and "refused" in r.note, r.note)
ocr = Ocr(CFG, ["FLASHING WRAPS 6 INCHES UP THE CURB"])
r = ocr.read_blind_page(BlindPage(page_number=1, image_png=png(scan())))
check("a real scan is read", r.resolved and "6 INCHES" in r.ocr_text and ocr.calls > 0, r.note)

print(f"=== test_ocr_gate: PASS ({len(PASSED)} checks) ===")
