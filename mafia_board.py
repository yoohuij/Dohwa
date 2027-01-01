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


@lru_cache(maxsize=4)
def victory_bar(role):
    top = {"mafia": 109, "doctor": 347, "police": 585, "citizen": 823}[role]
    with Image.open(ROOT / "mafia" / "role-bars-preview.png") as sheet:
        strip = sheet.crop((16, top, 1521, top + 180)).convert("RGBA")
    mask = Image.new("L", strip.size)
    ImageDraw.Draw(mask).polygon([(0,32),(32,0),(1472,0),(1504,32),(1504,147),(1472,179),(32,179),(0,147)], fill=255)
    strip.putalpha(mask)
    return strip.resize((996, 119), Image.Resampling.LANCZOS)


def victory_icon(role):
    if role != "citizen":
        return asset("stickers/" + role, (88, 88))
    icon = Image.new("RGBA", (88, 88))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((9,46,79,80), radius=15, fill="#414e5e", outline="#fff8e7", width=4)
    draw.ellipse((22,4,66,49), fill="#414e5e", outline="#fff8e7", width=4)
    return icon


def render_victory(winner, rows, page, pages):
    background = "victory-mafia" if winner == "마피아" else "victory-survivor"
    image = asset(background, (1086, 1448)).copy()
    draw = ImageDraw.Draw(image)
    for i, (role, label, nickname, data) in enumerate(rows):
        y = 256 + i * 130
        image.alpha_composite(victory_bar(role), (45, y))
        image.alpha_composite(victory_icon(role), (72, y+15))
        photo = Image.new("RGBA", (74, 74), "#b6bdc5")
        if data:
            try:
                with Image.open(BytesIO(data)) as source:
                    photo.alpha_composite(ImageOps.fit(source.convert("RGBA"), photo.size, Image.Resampling.LANCZOS))
            except (OSError, ValueError):
                data = None
        if not data:
            photo.alpha_composite(victory_icon("citizen").resize((64,64)), (5,5))
        image.alpha_composite(photo, (180, y+22))
        light = role in ("mafia", "police")
        ink, edge = ("#ffffff", "#14171e") if light else ("#172026", "#ffffff")
        name = " ".join(nickname.split()) or "—"
        for size in range(43, 24, -2):
            face = font(size)
            if face.getlength(name) <= 503:
                break
        while len(name) > 1 and face.getlength(name) > 503:
            name = name[:-2] + "…"
        for x, value, style, anchor in ((291, name, face, "lm"), (919, label, font(36), "mm")):
            draw.text((x,y+59), value, font=style, anchor=anchor, fill=ink, stroke_width=3, stroke_fill=edge)
            draw.text((x,y+59), value, font=style, anchor=anchor, fill=ink, stroke_width=1)
    if pages > 1:
        draw.text((1016, 197), f"{page+1} / {pages}", font=font(27), anchor="rm", fill="white", stroke_width=2, stroke_fill="#263044")
    output = BytesIO()
    image.convert("RGB").save(output, "PNG", compress_level=3)
    output.seek(0)
    return output
