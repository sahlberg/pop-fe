#!/usr/bin/env python3
# coding: utf-8
#
# "PS Classic style" PIC0: an info panel with the game's title, a region
# flag, a short description, the disc id and PS3/PSP badges.
#
# The layout is designed for the PSP's 310x180 PIC0 and scales to any
# size with the same height-to-width ratio as PS3's 1000x560.
#
import math
import os
import re
import urllib.parse

from PIL import Image, ImageDraw, ImageFont, ImageFilter

try:
    from db import disc_by_md5
except ImportError:
    disc_by_md5 = {}
try:
    from descriptions import description_by_serial
except ImportError:
    description_by_serial = {}

H = 180                   # layout height; widths follow the output's aspect

_FONT_DIRS = [
    '/usr/share/fonts/google-noto',
    '/usr/share/fonts/truetype/noto',
    '/usr/share/fonts/noto',
]
_FONT_FILES = {
    'Regular': ['NotoSans-Regular.ttf', 'DejaVuSans.ttf', 'arial.ttf', 'Arial.ttf'],
    'Bold': ['NotoSans-Bold.ttf', 'DejaVuSans-Bold.ttf', 'arialbd.ttf', 'Arial Bold.ttf'],
}
_FONT_DIRS += [
    '/usr/share/fonts/dejavu-sans-fonts',
    '/usr/share/fonts/truetype/dejavu',
    'C:/Windows/Fonts',
    '/System/Library/Fonts/Supplemental',
    '/Library/Fonts',
]
_font_path = {}


def _find_font(style):
    if style not in _font_path:
        _font_path[style] = None
        for name in _FONT_FILES[style]:
            for d in _FONT_DIRS:
                p = os.path.join(d, name)
                if os.path.exists(p):
                    _font_path[style] = p
                    break
            if _font_path[style]:
                break
    return _font_path[style]


class _Canvas:
    """Everything is laid out in panel units (180 high) and drawn at
    s pixels per unit, then scaled down."""

    def __init__(self, w, s):
        self.w, self.s = w, s
        self.im = Image.new('RGBA', (round(w * s), round(H * s)), (0, 0, 0, 0))
        self._fonts = {}

    def font(self, style, px):
        key = (style, px)
        if key not in self._fonts:
            p = _find_font(style)
            size = round(px * self.s)
            self._fonts[key] = ImageFont.truetype(p, size) if p else ImageFont.load_default(size)
        return self._fonts[key]

    def text_shadow(self, xy, text, font, fill=(255, 255, 255), shadow=(0, 0, 0, 200), off=1.0, blur=1.2):
        s = self.s
        x, y = xy
        bb = font.getbbox(text)
        pad = round((blur * 3 + off) * s)
        lw, lh = bb[2] + 2 * pad, bb[3] + 2 * pad
        lay = Image.new('RGBA', (lw, lh), (0, 0, 0, 0))
        ImageDraw.Draw(lay).text((pad + off * s, pad + off * s), text, font=font, fill=shadow)
        lay = lay.filter(ImageFilter.GaussianBlur(blur * s))
        self.im.alpha_composite(lay, (max(0, round(x) - pad), max(0, round(y) - pad)),
                                (max(0, pad - round(x)), max(0, pad - round(y))))
        ImageDraw.Draw(self.im).text((x, y), text, font=font, fill=fill)


def _rounded_mask(size, r):
    m = Image.new('L', size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=r, fill=255)
    return m


# ---------------------------------------------------------------- flags
def _star(d, cx, cy, r, fill):
    pts = []
    for i in range(10):
        a = -math.pi / 2 + i * math.pi / 5
        rr = r if i % 2 == 0 else r * 0.4
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    d.polygon(pts, fill=fill)


def draw_flag(code, w, h):
    im = Image.new('RGB', (w, h), 'white')
    d = ImageDraw.Draw(im)
    if code == 'JP':
        r = h * 0.3
        d.ellipse((w / 2 - r, h / 2 - r, w / 2 + r, h / 2 + r), fill=(188, 0, 45))
    elif code == 'EU':
        d.rectangle((0, 0, w, h), fill=(0, 51, 153))
        for i in range(12):
            a = i * math.pi / 6
            _star(d, w / 2 + h * 0.33 * math.cos(a), h / 2 + h * 0.33 * math.sin(a), h * 0.06, (255, 204, 0))
    elif code == 'US':
        for i in range(13):
            d.rectangle((0, i * h / 13, w, (i + 1) * h / 13), fill=(178, 34, 52) if i % 2 == 0 else 'white')
        cw, ch = w * 0.4, h * 7 / 13
        d.rectangle((0, 0, cw, ch), fill=(60, 59, 110))
        for row in range(5):
            for col in range(6 if row % 2 == 0 else 5):
                x = cw * (col + (0.5 if row % 2 == 0 else 1.0)) / 6.2 + cw * 0.02
                _star(d, x, ch * (row + 0.6) / 5.2, h * 0.035, 'white')
    elif code in ('DE', 'NL'):
        cols = [(0, 0, 0), (221, 0, 0), (255, 206, 0)] if code == 'DE' else [(174, 28, 40), 'white', (33, 70, 139)]
        for i, c in enumerate(cols):
            d.rectangle((0, i * h / 3, w, (i + 1) * h / 3), fill=c)
    elif code in ('FR', 'IT'):
        cols = [(0, 35, 149), 'white', (237, 41, 57)] if code == 'FR' else [(0, 146, 70), 'white', (206, 43, 55)]
        for i, c in enumerate(cols):
            d.rectangle((i * w / 3, 0, (i + 1) * w / 3, h), fill=c)
    elif code == 'ES':
        d.rectangle((0, 0, w, h), fill=(170, 21, 27))
        d.rectangle((0, h / 4, w, 3 * h / 4), fill=(241, 191, 0))
    elif code == 'UK':
        d.rectangle((0, 0, w, h), fill=(1, 33, 105))
        t = h * 0.2
        d.line((0, 0, w, h), fill='white', width=round(t))
        d.line((0, h, w, 0), fill='white', width=round(t))
        d.line((0, 0, w, h), fill=(200, 16, 46), width=round(t / 3))
        d.line((0, h, w, 0), fill=(200, 16, 46), width=round(t / 3))
        d.rectangle((w / 2 - t, 0, w / 2 + t, h), fill='white')
        d.rectangle((0, h / 2 - t, w, h / 2 + t), fill='white')
        d.rectangle((w / 2 - t * 0.6, 0, w / 2 + t * 0.6, h), fill=(200, 16, 46))
        d.rectangle((0, h / 2 - t * 0.6, w, h / 2 + t * 0.6), fill=(200, 16, 46))
    return im


# ---------------------------------------------------------------- text
def _fit_title(c, title, maxw):
    """Shrink 16->13px, then cut at the first ':' or ' - ', then ellipsis."""
    def fits(t):
        for px in (16, 15, 14, 13):
            if c.font('Bold', px).getlength(t) <= maxw * c.s:
                return px
    px = fits(title)
    if px:
        return title, px
    m = re.search(r':| - ', title)
    if m and fits(title[:m.start()]):
        return title[:m.start()], fits(title[:m.start()])
    words = title.split()
    while words and not fits(' '.join(words) + '…'):
        words.pop()
    return ' '.join(words) + '…', 13


def _wrap(text, font, maxw):
    lines, cur = [], ''
    for w in text.split():
        t = (cur + ' ' + w).strip()
        if font.getlength(t) <= maxw:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + [cur]


# ---------------------------------------------------------------- panel
def render_pic0(title, text, disc_id, flag=None, translated=False, size=(310, 180)):
    """Render the panel at size. flag is 'US', 'EU', 'JP', 'DE', 'NL',
    'FR', 'IT', 'ES', 'UK' or None for no flag."""
    scale = size[1] / H
    w = size[0] / scale
    c = _Canvas(w, max(4, math.ceil(scale * 2.5)))
    s, im = c.s, c.im
    W, Hs = im.size

    # body: rounded dark panel, lighter header, thin light edge
    body = Image.new('RGBA', im.size)
    bd = ImageDraw.Draw(body)
    for y in range(Hs):
        f = y / Hs
        col = (42, 42, 44) if y < 40 * s else (20, 20, 22)
        k = (1 - f * 0.5) if y < 40 * s else (1 - (f - 0.22) * 0.4)
        bd.line((0, y, W, y), fill=(int(col[0] * k) + 6, int(col[1] * k) + 6, int(col[2] * k) + 6, 255))
    body.putalpha(_rounded_mask(im.size, 10 * s))
    im.alpha_composite(body)
    ImageDraw.Draw(im).rounded_rectangle((0, 0, W - 1, Hs - 1), radius=10 * s, outline=(120, 120, 124, 255), width=s)

    # title
    t, px = _fit_title(c, title, w - 74)
    c.text_shadow((12 * s, (21 - px * 0.62) * s), t, c.font('Bold', px))

    # 4-colour rule
    seg = (w - 2) / 4
    for i, col in enumerate([(196, 48, 43), (201, 160, 46), (92, 154, 60), (49, 99, 168)]):
        ImageDraw.Draw(im).rectangle(((1 + i * seg) * s, 40 * s, (1 + (i + 1) * seg) * s, 42 * s), fill=col)

    # flag in a white rounded box
    if flag:
        fx, fy, fw, fh = w - 48, 11, 36, 21
        fl = draw_flag(flag, (fw - 4) * s, (fh - 4) * s).convert('RGBA')
        box = Image.new('RGBA', (fw * s, fh * s), (255, 255, 255, 255))
        box.putalpha(_rounded_mask(box.size, 5 * s))
        inner = Image.new('RGBA', box.size, (0, 0, 0, 0))
        inner.paste(fl, (2 * s, 2 * s), _rounded_mask(fl.size, 3 * s))
        box.alpha_composite(inner)
        sh = Image.new('RGBA', im.size, (0, 0, 0, 0))
        sh.paste((0, 0, 0, 160), (round((fx + 1) * s), (fy + 1) * s, round((fx + fw + 1) * s), (fy + fh + 1) * s))
        im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(1.5 * s)))
        im.alpha_composite(box, (round(fx * s), fy * s))
        if translated:
            # solid round badge over the flag's lower-right corner
            r, cx, cy = 6.5, fx + fw - 1, fy + fh - 1
            sh = Image.new('RGBA', im.size, (0, 0, 0, 0))
            ImageDraw.Draw(sh).ellipse(((cx - r + 0.6) * s, (cy - r + 0.8) * s, (cx + r + 0.6) * s, (cy + r + 0.8) * s), fill=(0, 0, 0, 170))
            im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(1.0 * s)))
            ImageDraw.Draw(im).ellipse(((cx - r) * s, (cy - r) * s, (cx + r) * s, (cy + r) * s),
                                       fill=(230, 120, 20), outline=(255, 255, 255), width=round(1.2 * s))
            tf = c.font('Bold', 9)
            tb = tf.getbbox('T')
            ImageDraw.Draw(im).text((cx * s - (tb[0] + tb[2]) / 2, cy * s - (tb[1] + tb[3]) / 2), 'T', font=tf, fill='white')

    # description
    if text:
        for px in (12.5, 12, 11.5, 11):
            f = c.font('Regular', px)
            lines = _wrap(text, f, (w - 40) * s)
            if len(lines) <= 6:
                break
        lh = 15.2 if len(lines) <= 6 else 13.2      # last resort: 7 tighter lines
        for i, line in enumerate(lines[:7]):
            c.text_shadow((12 * s, (48 + i * lh) * s), line, f, off=0.8, blur=1.0)

    # disc id
    if disc_id:
        did = disc_id[:4] + '-' + disc_id[4:] if '-' not in disc_id else disc_id
        c.text_shadow((12 * s, 163 * s), did, c.font('Regular', 8.5), off=0.6, blur=0.8)

    # PS3 / PSP badges
    bx, by_, bw, bh = w - 44, 141, 34, 34
    ImageDraw.Draw(im).rounded_rectangle((bx * s, by_ * s, (bx + bw) * s, (by_ + bh) * s), radius=5 * s,
                                         fill=(16, 16, 18, 255), outline=(70, 70, 74, 255), width=s)
    for j, (lab, col) in enumerate([('PS3', (205, 45, 40)), ('PSP', (150, 196, 30))]):
        px0, py0 = bx + 4, by_ + 4 + j * 14
        ImageDraw.Draw(im).rounded_rectangle((px0 * s, py0 * s, (px0 + 26) * s, (py0 + 11) * s), radius=5 * s, fill=col)
        hl = Image.new('RGBA', im.size, (0, 0, 0, 0))
        ImageDraw.Draw(hl).rounded_rectangle(((px0 + 1) * s, (py0 + 1) * s, (px0 + 25) * s, (py0 + 5) * s), radius=3 * s, fill=(255, 255, 255, 60))
        im.alpha_composite(hl)
        bf = c.font('Bold', 8.5)
        tw = bf.getlength(lab)
        c.text_shadow(((px0 + 13) * s - tw / 2, (py0 - 0.4) * s), lab, bf, off=0.5, blur=0.6)

    return im.resize(size, Image.Resampling.LANCZOS)


# ---------------------------------------------------------------- game data
_REGION_FLAG = {
    'USA': 'US', 'USA, Canada': 'US',
    'Japan': 'JP', 'Japan, Asia': 'JP', 'Asia': 'JP',
    'Europe': 'EU', 'Europe, Australia': 'EU', 'Australia': 'EU', 'Scandinavia': 'EU',
    'Germany': 'DE', 'France': 'FR', 'Italy': 'IT', 'Spain': 'ES', 'UK': 'UK', 'Netherlands': 'NL',
    'Russia': 'EU', 'Portugal': 'EU', 'Sweden': 'EU', 'Denmark': 'EU', 'Norway': 'EU', 'Finland': 'EU',
}


def _flag_from_serial(disc_id):
    p = disc_id[:4].upper()
    if p[2] == 'U':
        return 'US'
    if p[2] == 'E':
        return 'EU'
    if p[2] in 'PM' or p in ('SIPS', 'PAPX'):
        return 'JP'
    return None


def clean_title(t):
    """'Legend of Dragoon, The (USA) (Disc 1)' -> 'The Legend of Dragoon'"""
    t = re.sub(r'\s*\([^)]*\)', '', t).strip()
    m = re.match(r'^(.*), (The|A|An)( - .*|: .*)?$', t)
    if m:
        t = m.group(2) + ' ' + m.group(1) + (m.group(3) or '')
    return t


def game_info(disc_id, md5=None, fallback_title=None):
    """Title, description, flag and translated-flag for a disc."""
    rd = disc_by_md5.get(md5, {}).get('title') if md5 else None
    desc = description_by_serial.get(disc_id, {})
    flag, translated = None, False
    if rd:
        tags = re.findall(r'\(([^)]*)\)', rd)
        if 'T' in tags:
            flag, translated = 'US', True     # fan translations: US flag for now
        else:
            for tag in tags:
                if tag in _REGION_FLAG:
                    flag = _REGION_FLAG[tag]
                    break
    if not flag:
        flag = _flag_from_serial(disc_id)
    if desc.get('short-title'):
        title = desc['short-title']
    elif rd:
        title = clean_title(rd)
    elif desc.get('title'):
        title = desc['title']
    else:
        title = (fallback_title or disc_id).title()
    return title, desc.get('text', ''), flag, translated


ISSUE_URL = 'https://github.com/sahlberg/pop-fe/issues/new'


def description_notice(disc_id, md5=None, fallback_title=None):
    """For the GUIs. None when the disc has a checked description, else
    (dialog title, message, URL of a pre-filled GitHub issue)."""
    desc = description_by_serial.get(disc_id)
    if desc and not desc.get('review'):
        return None
    title = game_info(disc_id, md5, fallback_title)[0]
    serial = disc_id[:4] + '-' + disc_id[4:]
    if desc:
        head = 'Can you help check this description?'
        msg = ('The description for %s was written by an AI and has not been '
               'checked by a person yet, so it may not be quite right.\n\n'
               'Do you know this game? Your help would make a real difference. '
               'A better text, or simply telling us the current one is fine, '
               'improves the panel for everyone who plays %s with pop-fe.' % (title, title))
    else:
        head = 'Can you help describe this game?'
        msg = ('There is no description for %s yet, so its info panel only '
               'shows the title.\n\n'
               'Do you know this game? A couple of sentences about what kind of '
               'game it is and what you do in it would make a real difference: '
               'your text will be shown to everyone who plays %s with pop-fe.' % (title, title))
    msg += ('\n\nIt only takes a minute. Click Yes and a GitHub page opens with '
            'everything filled in: write your text in your own words and send it. '
            'All you need is a free GitHub account (or just send a PR with '
            'the change).\n\n'
            'Would you like to help?')
    body = 'Game: %s\nDisc id: %s\n\n' % (title, serial)
    if desc:
        body += ('Current text (written by an AI, not checked yet):\n> %s\n\n'
                 'My suggestion (your own words are perfect; or just write '
                 '"the current text is fine"):\n\n' % desc['text'])
    else:
        body += ('My suggestion (a couple of sentences about what kind of game it is '
                 'and what you do in it; your own words are perfect):\n\n')
    url = ISSUE_URL + '?' + urllib.parse.urlencode(
        {'title': 'PS Classic description for %s (%s)' % (title, serial), 'body': body})
    return head, msg, url


# The panel's size as a fraction of PIC0; the rest of PIC0 stays transparent.
PANEL_SCALE = 0.9
# Where the panel's top-left corner goes, as a fraction of PIC0's size.
PANEL_OFFSET = (0.08, 0.05)


def create_pic0(disc_id, md5=None, fallback_title=None, size=(1000, 560),
                panel_scale=PANEL_SCALE, panel_offset=PANEL_OFFSET):
    """PIC0 with the panel. The defaults are tuned for the PS3 XMB;
    the PSP uses the whole 310x180 (panel_scale=1, panel_offset=(0, 0))."""
    title, text, flag, translated = game_info(disc_id, md5, fallback_title)
    panel = render_pic0(title, text, disc_id, flag, translated,
                        (round(size[0] * panel_scale), round(size[1] * panel_scale)))
    im = Image.new('RGBA', size, (0, 0, 0, 0))
    im.alpha_composite(panel, (round(size[0] * panel_offset[0]), round(size[1] * panel_offset[1])))
    return im


def create_psp_pic0(disc_id, md5=None, fallback_title=None):
    return create_pic0(disc_id, md5, fallback_title, (310, 180), 1.0, (0, 0))


if __name__ == '__main__':
    import sys
    # ps_classic.py DISC_ID [MD5] OUT.png [WxH]
    a = sys.argv[1:]
    size = (1000, 560)
    if len(a) and 'x' in a[-1] and a[-1].replace('x', '').isdigit():
        size = tuple(int(v) for v in a.pop().split('x'))
    out = a.pop()
    create_pic0(a[0], a[1] if len(a) > 1 else None, size=size).save(out)
