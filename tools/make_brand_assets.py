"""Derive the shipped UI/icon assets from the supplied Lines Dev Ltd master logo.

DEV-ONLY (needs Pillow; the application itself does not). The master artwork is never altered:
every derivative is a straight crop + resample of it, nothing is redrawn or recoloured.

    python tools/make_brand_assets.py
"""
from pathlib import Path
from PIL import Image

BRAND = Path(__file__).resolve().parent.parent / "app" / "static" / "brand"
master = Image.open(BRAND / "lines-dev-logo-master.png").convert("RGBA")

def resize(im, size):
    """Resample with premultiplied alpha so transparent edges never fringe."""
    from PIL import ImageChops
    r, g, b, al = im.split()
    pm = Image.merge("RGBA", (ImageChops.multiply(r, al), ImageChops.multiply(g, al), ImageChops.multiply(b, al), al))
    pm = pm.resize(size, Image.LANCZOS)
    r, g, b, al = pm.split()
    import numpy as np
    A = np.array(al).astype("float32"); A[A == 0] = 1
    ch = [Image.fromarray(np.clip(np.array(c).astype("float32") * 255 / A, 0, 255).astype("uint8")) for c in (r, g, b)]
    return Image.merge("RGBA", (*ch, al))

def crop(box, size, name):
    im = resize(master.crop(box), size)
    im.save(BRAND / name, optimize=True)
    return im

# full lock-up (mark + wordmark) for the navigation rail and About screen (transparent)
crop((120, 185, 905, 730), (480, 333), "lines-dev-logo.png")
# compact mark (brackets + lines), transparent, for the collapsed rail
crop((190, 175, 830, 575), (192, 120), "lines-dev-mark.png")

# application / favicon icons: the mark on a solid near-black rounded square
def icon(s):
    from PIL import ImageDraw
    big = s * 4
    base = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ImageDraw.Draw(base).rounded_rectangle((0, 0, big - 1, big - 1), radius=int(big * 0.2), fill=(13, 15, 18, 255))
    m = master.crop((190, 175, 830, 575))
    w = int(big * 0.86); h = int(w * m.height / m.width)
    base.alpha_composite(resize(m, (w, h)), ((big - w) // 2, (big - h) // 2))
    return base.resize((s, s), Image.LANCZOS)

for s in (16, 32, 48, 64, 180, 192, 512):
    icon(s).save(BRAND / f"icon-{s}.png", optimize=True)
icon(256).save(BRAND / "lines-dev.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("done")
