"""Developer preview: python preview_profiles.py SAMPLE_SOURCE_IMAGE."""
import io
import sys
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image, ImageDraw
from profile_card import COLORS, SIZE, render_card, font
from activity_stats import ActivitySummary

def main():
    root = Path(__file__).resolve().parent
    out = root / 'previews'
    out.mkdir(exist_ok=True)
    with Image.open(sys.argv[1]) as source:
        w,h = source.size
        avatar = source.crop((int(w*.038),int(h*.15),int(w*.468),int(h*.845)))
    data = io.BytesIO()
    avatar.save(data,format='PNG')
    thumbnail_width = 480
    thumbnail_height = round(thumbnail_width * SIZE[1] / SIZE[0])
    row_height = thumbnail_height + 42
    sheet = Image.new('RGB',(1500,row_height * 4),'#e6edf2')
    d = ImageDraw.Draw(sheet)
    summary = ActivitySummary(1248, 336000, (12, 68, 143), (4320, 20400, 47700))
    for index,category in enumerate(COLORS):
        card = render_card(data.getvalue(),'도화','도화의 쉼터',category,summary,9000,
                           created_at=datetime(2024,12,1,tzinfo=timezone.utc),
                           joined_at=datetime(2026,11,16,tzinfo=timezone.utc),permit=True)
        (out / f'card_{index+1:02}.png').write_bytes(card)
        with Image.open(io.BytesIO(card)) as image:
            thumbnail = image.resize((thumbnail_width,thumbnail_height),Image.Resampling.LANCZOS)
        x,y = 10+(index%3)*500,10+(index//3)*row_height
        sheet.paste(thumbnail,(x,y))
        d.text((x+thumbnail_width//2,y+thumbnail_height+13),category,font=font(22),fill='#17243b',anchor='mt')
    sheet.save(out/'all_cards.jpg',quality=92)

if __name__ == '__main__':
    main()
