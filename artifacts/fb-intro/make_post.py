#!/usr/bin/env python3
"""
Facebook intro post — AD veeha
1080×1350, no links, projects focus
"""
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import os

W, H  = 1080, 1350
DIR   = os.path.dirname(__file__)
OUT   = os.path.expanduser("~/Desktop/adveeha_intro.png")

# ─── Palette ───────────────────────────────────────────────────────────────────
BG_TOP    = (7,  11, 20)
BG_BOT    = (13, 20, 36)
CYAN      = (0,  215, 255)
GREEN     = (40, 205, 100)
GOLD      = (255,185,  30)
PURPLE    = (160, 80, 240)
WHITE     = (232,242,255)
SUBTEXT   = (120,145,175)
CARD_BG   = (16, 26, 42)
CARD_BORD = (32, 52, 82)
CHIP_BG   = (20, 33, 54)
CHIP_BORD = (42, 68,108)
DIVIDER   = (28, 46, 70)

# ─── Fonts ─────────────────────────────────────────────────────────────────────
NF = "/usr/share/fonts/truetype/noto/NotoSans-"
def F(v, s): return ImageFont.truetype(NF + v + ".ttf", s)

f_name  = F("ExtraBold",  80)
f_role  = F("SemiBold",   34)
f_sub   = F("Medium",     28)
f_label = F("Bold",       21)
f_body  = F("Regular",    28)
f_chip  = F("SemiBold",   24)
f_proj  = F("Bold",       27)
f_pdesc = F("Regular",    25)
f_badge = F("ExtraBold",  21)
f_intro = F("ExtraBold",  21)

# ─── Canvas + gradient ────────────────────────────────────────────────────────
img = Image.new("RGB", (W, H), BG_TOP)
d   = ImageDraw.Draw(img)
for y in range(H):
    t = y / H
    c = tuple(int(BG_TOP[i]*(1-t) + BG_BOT[i]*t) for i in range(3))
    d.line([(0, y), (W, y)], fill=c)

# ─── Glow blobs ───────────────────────────────────────────────────────────────
glow = Image.new("RGB", (W, H), (0,0,0))
gd   = ImageDraw.Draw(glow)
gd.ellipse([-350,-280, 450, 400], fill=(0,  55, 95))
gd.ellipse([680,  880,1500,1680], fill=(18, 38,115))
gd.ellipse([720, -280,1520, 380], fill=(55, 18, 85))
gd.ellipse([180,  780,  880,1380],fill=(0,  48, 68))
glow = glow.filter(ImageFilter.GaussianBlur(195))
img  = Image.blend(img, glow, 0.62)
d    = ImageDraw.Draw(img)

# ─── Top bar ──────────────────────────────────────────────────────────────────
d.rectangle([0, 0, W, 8], fill=CYAN)

# ─── INTRODUCTION badge ───────────────────────────────────────────────────────
btxt = "✦   INTRODUCTION   ✦"
bw   = int(d.textlength(btxt, font=f_intro))
bx0, by0 = (W-bw)//2 - 30, 34
bx1, by1 = bx0+bw+60, by0+44
d.rounded_rectangle([bx0,by0,bx1,by1], radius=22, fill=(0,28,52), outline=CYAN, width=2)
d.text((bx0+30, by0+8), btxt, font=f_intro, fill=CYAN)

# ─── Avatar ───────────────────────────────────────────────────────────────────
S   = 300
ava = Image.open(os.path.join(DIR,"avatar.png")).convert("RGB").resize((S,S))
msk = Image.new("L",(S,S),0)
ImageDraw.Draw(msk).ellipse([0,0,S,S], fill=255)
ax  = (W-S)//2
ay  = 108

# glow halo
halo = Image.new("RGBA",(W,H),(0,0,0,0))
hd   = ImageDraw.Draw(halo)
for r,a in [(S+40,18),(S+26,50),(S+14,100)]:
    hcx,hcy = ax+S//2, ay+S//2
    hd.ellipse([hcx-r//2,hcy-r//2,hcx+r//2,hcy+r//2], outline=(*CYAN,a), width=5)
img = Image.alpha_composite(img.convert("RGBA"), halo).convert("RGB")
d   = ImageDraw.Draw(img)

acx,acy = ax+S//2, ay+S//2
d.ellipse([acx-S//2-11,acy-S//2-11,acx+S//2+11,acy+S//2+11], outline=CYAN, width=5)
img.paste(ava,(ax,ay),msk)
d = ImageDraw.Draw(img)

# ─── Name ─────────────────────────────────────────────────────────────────────
y = ay+S+40
name = "AD veeha"
nw   = int(d.textlength(name, font=f_name))
# drop shadow
d.text(((W-nw)//2+3, y+3), name, font=f_name, fill=(0,0,0))
d.text(((W-nw)//2,   y),   name, font=f_name, fill=WHITE)
y += 94

# ─── Roles ────────────────────────────────────────────────────────────────────
r1 = "Full-Stack Developer  •  AI/ML Engineer"
r1w = int(d.textlength(r1, font=f_role))
d.text(((W-r1w)//2, y), r1, font=f_role, fill=GREEN)
y += 48

r2 = "Crypto Trading Systems  •  FinTech  •  Web3"
r2w = int(d.textlength(r2, font=f_sub))
d.text(((W-r2w)//2, y), r2, font=f_sub, fill=CYAN)
y += 62

# ─── Thin divider ─────────────────────────────────────────────────────────────
d.line([(110,y),(W-110,y)], fill=DIVIDER, width=2)
y += 32

# ─── PROJECTS section label ───────────────────────────────────────────────────
pl = "FEATURED PROJECTS"
plw = int(d.textlength(pl, font=f_label))
d.text(((W-plw)//2, y), pl, font=f_label, fill=SUBTEXT)
y += 38

# ─── Project cards ────────────────────────────────────────────────────────────
projects = [
    {
        "icon":  "📈",
        "title": "AI Crypto Trading Platform",
        "desc":  "Real-time signals • 10 strategies • ML scoring • Telegram bot",
        "color": CYAN,
    },
    {
        "icon":  "🤖",
        "title": "Algorithmic Trading Bot",
        "desc":  "Auto SL/TP/Trailing • Futures • Live Binance integration",
        "color": GREEN,
    },
    {
        "icon":  "🧩",
        "title": "Chrome Extensions Suite",
        "desc":  "5 Marketplace extensions • Manifest V3 • Automation workflows",
        "color": PURPLE,
    },
    {
        "icon":  "🎬",
        "title": "AI Video Generator",
        "desc":  "Urdu historical stories • RTL support • Multi-provider AI",
        "color": GOLD,
    },
]

CARD_W = W - 100
CARD_H = 90
CARD_X = 50

for proj in projects:
    col  = proj["color"]
    # card bg
    d.rounded_rectangle(
        [CARD_X, y, CARD_X+CARD_W, y+CARD_H],
        radius=18, fill=CARD_BG, outline=CARD_BORD, width=1
    )
    # left color stripe
    d.rounded_rectangle(
        [CARD_X, y, CARD_X+6, y+CARD_H],
        radius=4, fill=col
    )
    # icon
    d.text((CARD_X+26, y+18), proj["icon"], font=f_proj, fill=WHITE)
    # title
    d.text((CARD_X+80, y+12), proj["title"], font=f_proj, fill=WHITE)
    # desc
    d.text((CARD_X+80, y+50), proj["desc"],  font=f_pdesc, fill=SUBTEXT)
    y += CARD_H + 14

y += 20

# ─── Thin divider ─────────────────────────────────────────────────────────────
d.line([(110,y),(W-110,y)], fill=DIVIDER, width=2)
y += 32

# ─── TECH STACK label ─────────────────────────────────────────────────────────
tl = "TECH STACK"
tlw = int(d.textlength(tl, font=f_label))
d.text(((W-tlw)//2, y), tl, font=f_label, fill=SUBTEXT)
y += 38

# ─── Chips ────────────────────────────────────────────────────────────────────
chips    = ["Python","JavaScript","React","Flask","AI / ML",
            "REST APIs","PostgreSQL","Electron","Algorithmic Trading"]
chip_h   = 48
chip_gap = 11
cx_cur   = 60

for chip in chips:
    cw = int(d.textlength(chip, font=f_chip)) + 42
    if cx_cur + cw > W - 60:
        cx_cur = 60
        y += chip_h + chip_gap
    d.rounded_rectangle(
        [cx_cur, y, cx_cur+cw, y+chip_h],
        radius=chip_h//2, fill=CHIP_BG, outline=CHIP_BORD, width=1
    )
    d.text((cx_cur+21, y+11), chip, font=f_chip, fill=WHITE)
    cx_cur += cw + chip_gap

y += chip_h + 36

# ─── Bottom bar ───────────────────────────────────────────────────────────────
d.rectangle([0, H-8, W, H], fill=CYAN)

# ─── Save ─────────────────────────────────────────────────────────────────────
img.save(OUT, quality=97)
print(f"Saved → {OUT}")
