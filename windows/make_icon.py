"""Turn launcher/icon-preview.png into a multi-size Windows .ico (16 to 256 px)."""
from pathlib import Path
import sys

from PIL import Image

HERE = Path(__file__).parent
SRC = HERE.parent / "launcher" / "icon-preview.png"
OUT = HERE / "AgentDashboard.ico"
SIZES = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

img = Image.open(SRC).convert("RGBA")
img.save(OUT, format="ICO", sizes=SIZES)
print(f"wrote {OUT} with sizes {[s[0] for s in SIZES]}")
sys.exit(0)
