from functools import lru_cache
from io import BytesIO
from pathlib import Path
from random import Random
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent / "assets"
COLORS = {"mafia": "red", "doctor": "green", "police": "navy"}
SIZE = (268, 284)


@lru_cache(maxsize=24)
def asset(path, size, angle=0):
    with Image.open(ROOT / "mafia" / (path + ".png")) as source:
        img = source.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
    return img.rotate(angle, Image.Resampling.BICUBIC, expand=True) if angle else img


@lru_cache(maxsize=32)
def font(size):
    return ImageFont.truetype(str(ROOT / "NanumGothic-Regular.ttf"), size)


def blood_overlay(card):
    width = round(230 * 1.45)
    height = round(266 * 1.45)
    splash = asset("stickers/blood", (width, height))
    layer = Image.new("RGBA", SIZE)
    layer.alpha_composite(splash, (264 - width, 280 - height))
    alpha = layer.getchannel("A")
    for y in range(116):
        for x in range(SIZE[0]):
            alpha.putpixel((x, y), int(alpha.getpixel((x, y)) * max(0, (y-16)/100)))
    layer.putalpha(alpha)
    card.alpha_composite(layer)
    draw = ImageDraw.Draw(card)
    rng = Random(73)
    for cx, cy in ((43, 22), (105, 47), (26, 79), (71, 117)):
        for i in range(10):
            x, y = cx + rng.randint(-12, 13), cy + rng.randint(-10, 14)
            r = 4 if i == 0 else rng.choice((1, 1, 2, 2))
            color = rng.choice(("#650a0b", "#8c1011", "#a01717"))
            dx, dy = (218-x)/180, (233-y)/180
            draw.polygon([(x-r*dy,y+r*dx),(x+r*dy,y-r*dx),(x+dx*r*5,y+dy*r*5)], fill=color)
            draw.ellipse((x-r, y-r, x+r, y+r), fill=color)


def player_card(name, data, suspicion, reason):
    color = "gray" if reason else COLORS.get(suspicion, "white")
    card = asset("board/" + color, SIZE).copy()
    photo = Image.new("RGB", (232, 194), "#cdcac6")
    if data:
        try:
            with Image.open(BytesIO(data)) as source:
                portrait = ImageOps.fit(source.convert("RGBA"), photo.size, Image.Resampling.LANCZOS)
                photo.paste(portrait, mask=portrait.getchannel("A"))
        except (OSError, ValueError):
            data = None
    if not data:
        pen = ImageDraw.Draw(photo)
        pen.ellipse((72, 21, 160, 110), fill="#797c80")
        pen.rounded_rectangle((31, 116, 201, 254), radius=65, fill="#797c80")
        pen.text((116, 71), "?", font=font(64), fill="white", anchor="mm", stroke_width=1)
    card.paste(ImageOps.grayscale(photo).convert("RGB") if reason else photo, (18, 20))
    if reason == "투표 사망":
        card.alpha_composite(asset("stickers/vote", (186, 186)), (41, 24))
    elif reason == "밤 사망":
        blood_overlay(card)
    elif reason:
        pen = ImageDraw.Draw(card)
        pen.line((59, 40, 209, 194), "#951c22", 10)
        pen.line((209, 40, 59, 194), "#951c22", 10)
    elif suspicion in COLORS:
        width, angle, x, y = {"mafia": (64, -17, 217, 212), "doctor": (62, -5, 223, 210),
                              "police": (72, -30, 222, 189)}[suspicion]
        icon = asset("stickers/" + suspicion, (width, width), angle)
        card.alpha_composite(icon, (x - icon.width // 2, y - icon.height // 2))
    pen = ImageDraw.Draw(card)
    text = " ".join((name or "none").split())
    face = font(28)
    for size in range(28, 17, -2):
        face = font(size)
        if face.getlength(text) <= 205:
            break
    while len(text) > 1 and face.getlength(text) > 205:
        text = text[:-2] + "…"
    dark = color in ("red", "navy")
    pen.text((134, 250), text, font=face, anchor="mm", fill="white" if dark else "#242021",
             stroke_width=2 if reason == "밤 사망" else 0, stroke_fill="#e6dfd7")
    return card


def render_board(rows):
    image = asset("board/clipboard", (1204, 1306)).copy()
    for index in range(9):
        row = rows[index] if index < len(rows) else (None, None, None, None)
        image.alpha_composite(player_card(*row), (175 + 296 * (index % 3), 312 + 298 * (index // 3)))
    output = BytesIO()
    image.save(output, "PNG", compress_level=3)
    output.seek(0)
    return output
