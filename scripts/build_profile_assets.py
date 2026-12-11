#!/usr/bin/env python3
"""Build the images and the data sections that the profile READMEs show.

    python3 scripts/build_profile_assets.py            # fetch live stats, rebuild everything
    python3 scripts/build_profile_assets.py --offline  # reuse images/data/law-stats.json

Writes:
  images/icons/{executive,assembly,judicial}.png     round, transparent, 192 px
  images/svg/<name>[-en]-{light,dark}.svg             hero, branches, executive, timeline,
                                                      docs, laws, enacted, articles, lang
  images/svg/<name>[-en]-narrow.svg                   the same, laid out for phones (both themes)
  images/data/law-stats.json                          the stats the charts were drawn from
  profile/README.md, profile/README.en.md             the block between the stats markers

Stats come from the public, read-only MCP server of the law system
(https://law.cksc.tw/mcp). Unit names follow the Legislation repo's models
(src/ts/models/document-enums.ts, legislation-enums.ts).
macOS only: logos are decoded with `sips`, stats fetched with `curl`. No other dependencies.
"""
import argparse
import base64
import datetime as dt
import json
import re
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGES = ROOT / "images"
ICONS = IMAGES / "icons"
SVGS = IMAGES / "svg"
DATA = IMAGES / "data" / "law-stats.json"
READMES = {"zh": ROOT / "profile" / "README.md", "en": ROOT / "profile" / "README.en.md"}
RAW = "https://raw.githubusercontent.com/CKStudentCouncil/.github/main/images"
LAW_MCP = "https://law.cksc.tw/mcp"
FIRST_REIGN = (79, 1)  # the law system holds documents from 79-1 on
ICON_PX = 192

LOGOS = {
    # key: (file in images/, background is white rather than transparent)
    "executive": ("ExecutiveDepatment.jpg", True),
    "assembly": ("StudentAssembly.png", True),
    "judicial": ("JudicialCommittee.png", False),
}

# Colors. Diagram colors (exec/asm/jud) are text-safe tones of the logos' hues:
# 行政部門 purple, 班代大會 seal gold, 評議委員會 navy. Chart marks (m*) are the same
# hues stepped to pass the data-viz checks (lightness band, chroma floor, CVD
# separation all-pairs, 3:1 contrast) on GitHub's page backgrounds.
THEMES = {
    "light": dict(bg="#ffffff", ink="#1f2328", muted="#59636e", rule="#d1d9e0",
                  gold="#80611a", exec="#6b4f78", asm="#80611a", jud="#24427c",
                  mexec="#a874bd", masm="#a4780e", mjud="#254c96", mconst="#24292f", moff="#afb8c1"),
    "dark": dict(bg="#0d1117", ink="#e6edf3", muted="#9198a1", rule="#3d444d",
                 gold="#d6b25e", exec="#c3a9d0", asm="#d6b25e", jud="#93abe0",
                 mexec="#b785cb", masm="#c09337", mjud="#3860ac", mconst="#c9d1d9", moff="#545d68"),
}

SERIF = "'Noto Serif TC','Source Han Serif TC','Songti TC','STSong','PMingLiU',serif"
SANS = "'PingFang TC','Noto Sans TC','Source Han Sans TC','Microsoft JhengHei',system-ui,sans-serif"

# ---------------------------------------------------------------- names (from the Legislation models)

BRANCH = {  # chart series: key → (zh, en)
    "const": ("憲章", "Constitution"),
    "exec": ("行政部門", "Executive Department"),
    "asm": ("班代大會", "Student Council"),
    "jud": ("評議委員會", "Judicial Committee"),
}
CATEGORY = {  # LegislationCategory: zh translation → (model key, branch)
    "憲章": ("Constitution", "const"),
    "主席與副主席": ("Chairman", "exec"),
    "行政部門": ("ExecutiveDepartment", "exec"),
    "班代大會": ("StudentCouncil", "asm"),
    "評議委員會": ("JudicialCommittee", "jud"),
    "行政命令": ("ExecutiveOrder", "exec"),
    "班代大會命令": ("StudentCouncilOrder", "asm"),
    "評議委員會命令": ("JudicialCommitteeOrder", "jud"),
    "選舉委員會命令": ("VotingCommitteeOrder", "exec"),
}
LAW_GROUPS = [(None, ["憲章"]),
              ("Law", ["主席與副主席", "行政部門", "班代大會", "評議委員會"]),
              ("Order", ["行政命令", "班代大會命令", "評議委員會命令", "選舉委員會命令"])]
TYPE = {"Law": ("法律", "Laws"), "Order": ("命令", "Orders")}
DIVISIONS = [  # DocumentSpecificIdentity: (zh, en, zh duties, en duties)
    ("學生權益股", "Student Rights", "權益・校規", "Rights · school rules"),
    ("活動股", "Events", "活動・聯展", "Events · club fair"),
    ("總務股", "General Affairs", "預算・會產", "Budget · assets"),
    ("服務股", "Service", "特約・紀念品", "Shops · souvenirs"),
    ("文宣股", "Documentation", "刊物・文宣", "Publications"),
    ("公共關係股", "Public Relations", "友校・社群", "Schools · social"),
    ("資訊股", "InfoTech", "會網・系統", "Websites · systems"),
]
FROZEN = "已遭凍結或失效"
STATUS_EN = {"現行": "In force", FROZEN: "Frozen or void"}
LAW_EN = {  # informal English titles, by law id
    "CO001": "Constitution", "JCO002": "Litigation Code", "SC001": "Student Council Organisation Act",
    "CH002": "Chairman Election and Recall Act", "SC005": "Student Council Powers Act",
    "ED005": "Budget Act", "SCO002": "Student Council Rules of Procedure",
    "JC001": "Judicial Committee Organisation Act", "ED002": "Initiative, Referendum and Voting Act",
    "SC006": "Class Representatives Conduct Act", "SC003": "Legislation Standards Act",
    "SC004": "Student Council Committees Act", "ED001": "Executive Department Organisation Act",
    "ED003": "Electoral Commission Organisation Act", "SC007": "Election Supervision Committee Act",
    "ED006": "Final Accounts Act", "CH003": "Chairman Succession Act", "CH004": "Cross-Branch Meetings Act",
}
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def short_name(name):
    return re.sub(r"^臺北市立建國(高級)?中學班聯會", "", name) or name


def law_title(law, lang):
    return LAW_EN.get(law["id"], short_name(law["name"])) if lang == "en" else short_name(law["name"])


def date_text(iso, lang, short=False):
    y, m, d = (int(x) for x in iso.split("-"))
    if lang == "zh":
        return iso if short else f"{y} 年 {m} 月 {d} 日"
    month = MONTHS[m - 1] if short else dt.date(y, m, d).strftime("%B")
    return f"{d} {month} {y}"


# ---------------------------------------------------------------- terms

def current_reign(today):
    """(屆, 期間). 屆 = 學年開始那年的西元年 - 1945; 第一期間 8–1 月, 第二期間 2–7 月."""
    if today.month >= 8:
        return today.year - 1945, 1
    return today.year - 1946, 1 if today.month == 1 else 2


def reigns(until):
    t, p = FIRST_REIGN
    out = []
    while (t, p) <= until:
        out.append((t, p))
        t, p = (t, 2) if p == 1 else (t + 1, 1)
    return out


def reign_months(reign, lang):
    t, p = (int(x) for x in reign.split("-"))
    y = t + 1945
    a, b = ((y, 8), (y + 1, 1)) if p == 1 else ((y + 1, 2), (y + 1, 7))
    if lang == "zh":
        return f"{a[0]}.{a[1]}–{b[0]}.{b[1]}"
    return f"{MONTHS[a[1] - 1]} {a[0]} – {MONTHS[b[1] - 1]} {b[0]}"


# ---------------------------------------------------------------- data

def mcp(tool, args):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": args}})
    # curl rather than urllib: it uses the system's certificate store
    raw = subprocess.run(["curl", "-sS", "--fail", "--max-time", "30", "-X", "POST", LAW_MCP,
                          "-H", "Content-Type: application/json",
                          "-H", "Accept: application/json, text/event-stream",
                          "-A", "cksc-profile-build", "--data-binary", "@-"],
                         input=body, capture_output=True, text=True, check=True).stdout
    if not raw.lstrip().startswith("{"):  # server-sent events
        raw = next(line[5:] for line in raw.splitlines() if line.startswith("data:"))
    return json.loads(json.loads(raw)["result"]["content"][0]["text"])


def fetch_stats(today):
    now = current_reign(today)
    laws = [{k: l[k] for k in ("id", "name", "category", "type", "status", "articles",
                               "enacted", "last_amended", "url")}
            for l in mcp("list_legislation", {})["legislation"]]
    docs = []
    for t, p in reigns(now):
        r = f"{t}-{p}"

        def count(**kw):
            return mcp("search_documents", {"reign": r, "limit": 1, **kw})["total"]

        row = {"reign": r, "total": count(), "exec": count(**{"from": ["主席", "行政部門"]}),
               "asm": count(**{"from": "班代大會"}), "jud": count(**{"from": "評議委員會"})}
        row["other"] = max(0, row["total"] - row["exec"] - row["asm"] - row["jud"])
        docs.append(row)
        print(f"  {r}: {row['total']} documents")
    return {"fetched": today.isoformat(), "current": f"{now[0]}-{now[1]}",
            "source": LAW_MCP, "legislation": laws, "documents": docs}


# ---------------------------------------------------------------- logos → icons

def decode(src: Path, size: int):
    """Decode an image to RGBA rows, resized to size×size, via sips → BMP."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "x.bmp"
        subprocess.run(["sips", "-s", "format", "bmp", "-z", str(size), str(size),
                        str(src), "--out", str(out)], check=True, capture_output=True)
        data = out.read_bytes()
    off = struct.unpack_from("<I", data, 10)[0]
    w, h = struct.unpack_from("<ii", data, 18)
    n = struct.unpack_from("<H", data, 28)[0] // 8
    stride = ((n * 8 * w + 31) // 32) * 4
    rows = []
    for y in range(abs(h)):
        row = data[off + y * stride: off + y * stride + w * n]
        rows.append([[row[x * n + 2], row[x * n + 1], row[x * n], row[x * n + 3] if n == 4 else 255]
                     for x in range(w)])
    if h > 0:
        rows.reverse()
    if all(p[3] == 0 for r in rows for p in r):  # BMP writers may leave alpha unused
        for r in rows:
            for p in r:
                p[3] = 255
    return w, abs(h), rows


def disc_radius(w, rows, white_bg):
    """Half the width of the logo's disc, measured along the middle row."""
    mid = rows[len(rows) // 2]

    def is_bg(p):
        return p[3] < 128 or (white_bg and min(p[:3]) > 236)

    left = next(x for x in range(w) if not is_bg(mid[x]))
    right = next(x for x in range(w - 1, -1, -1) if not is_bg(mid[x]))
    return (right - left + 1) / 2


def write_png(path: Path, w, h, rows):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    raw, prev = bytearray(), bytes(w * 4)
    for r in rows:
        cur = bytes(v for p in r for v in p)
        sub = bytes((cur[i] - (cur[i - 4] if i >= 4 else 0)) & 255 for i in range(len(cur)))
        up = bytes((cur[i] - prev[i]) & 255 for i in range(len(cur)))
        best = min(((0, cur), (1, sub), (2, up)), key=lambda c: sum(b if b < 128 else 256 - b for b in c[1]))
        raw += bytes([best[0]]) + best[1]
        prev = cur
    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
                     + chunk(b"IEND", b""))


def build_icon(key):
    name, white_bg = LOGOS[key]
    w, h, rows = decode(IMAGES / name, ICON_PX)
    r = disc_radius(w, rows, white_bg) - 0.5
    c = (w - 1) / 2
    for y, row in enumerate(rows):
        for x, p in enumerate(row):
            d = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
            cover = max(0.0, min(1.0, r - d + 0.5))  # anti-aliased edge
            p[3] = round(p[3] * cover)
            if p[3] == 0:
                p[0] = p[1] = p[2] = 0
    out = ICONS / f"{key}.png"
    write_png(out, w, h, rows)
    return out


# ---------------------------------------------------------------- svg helpers

BASE_CSS = f"""
.serif{{font-family:{SERIF}}}
.sans{{font-family:{SANS}}}
.num{{font-variant-numeric:tabular-nums}}
.rise{{animation:rise .9s cubic-bezier(.16,1,.3,1) both}}
.fade{{animation:fade .7s ease-out both}}
.pop{{animation:pop .8s cubic-bezier(.2,.8,.25,1.15) both;transform-box:fill-box;transform-origin:center}}
.draw{{stroke-dasharray:1;animation:draw 1s cubic-bezier(.45,0,.2,1) both}}
.growx{{animation:growx .9s cubic-bezier(.16,1,.3,1) both;transform-box:fill-box;transform-origin:0 50%}}
.growy{{animation:growy .9s cubic-bezier(.16,1,.3,1) both;transform-box:fill-box;transform-origin:50% 100%}}
.pulse{{opacity:0;animation:pulse 2.6s ease-out 3.4s infinite;transform-box:fill-box;transform-origin:center}}
.flow{{opacity:0;offset-rotate:0deg}}
@keyframes rise{{from{{opacity:0;transform:translateY(10px)}}}}
@keyframes fade{{from{{opacity:0}}}}
@keyframes pop{{from{{opacity:0;transform:scale(.86)}}}}
@keyframes draw{{from{{stroke-dashoffset:1}}}}
@keyframes growx{{from{{transform:scaleX(0)}}}}
@keyframes growy{{from{{transform:scaleY(0)}}}}
@keyframes pulse{{0%{{opacity:.75;transform:scale(1)}}100%{{opacity:0;transform:scale(2.8)}}}}
@media (prefers-reduced-motion:reduce){{*{{animation:none!important}}.pulse,.flow{{display:none}}}}
"""


def svg(w, h, body, title, css="", lang="zh"):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="{title}" xml:lang="{'zh-Hant-TW' if lang == 'zh' else 'en-GB'}">
<title>{title}</title>
<style>{BASE_CSS}{css}</style>
{body}
</svg>
"""


def at(delay, dur=None):
    s = f"animation-delay:{delay:.2f}s"
    return s + (f";animation-duration:{dur:.2f}s" if dur else "")


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text(x, y, s, size, fill, cls="sans", anchor="middle", weight=None, spacing=None, delay=None, anim="fade", extra=""):
    attrs = [f'x="{x:.1f}"', f'y="{y:.1f}"', f'font-size="{size}"', f'fill="{fill}"', f'text-anchor="{anchor}"']
    if weight:
        attrs.append(f'font-weight="{weight}"')
    if spacing:
        attrs.append(f'letter-spacing="{spacing}"')
    klass = cls + (f" {anim}" if delay is not None else "")
    style = f' style="{at(delay)}"' if delay is not None else ""
    return f'<text class="{klass}" {" ".join(attrs)}{style}{extra}>{s}</text>'


def line(d, stroke, width=1.5, delay=0.0, dur=1.0, dash=None, linear=False):
    extra = f' stroke-dasharray="{dash}"' if dash else ""
    cls = "" if dash else ' class="draw"'
    timing = ";animation-timing-function:linear" if linear else ""
    style = f' style="{at(delay, dur)}{timing}"' if not dash else ""
    return (f'<path{cls} d="{d}" fill="none" stroke="{stroke}" stroke-width="{width}" '
            f'stroke-linecap="round" stroke-linejoin="round" pathLength="1"{extra}{style}/>')


def arrow(x, y, direction, fill, delay, size=6):
    s = size
    pts = {
        "left": f"M{x},{y} l{s * 1.6},{-s} v{2 * s} z",
        "right": f"M{x},{y} l{-s * 1.6},{-s} v{2 * s} z",
        "down": f"M{x},{y} l{-s},{-s * 1.6} h{2 * s} z",
        "up": f"M{x},{y} l{-s},{s * 1.6} h{2 * s} z",
    }[direction]
    return f'<path class="fade" d="{pts}" fill="{fill}" style="{at(delay)}"/>'


def ring(cx, cy, r):
    return f"M{cx},{cy - r} A{r},{r} 0 1 1 {cx},{cy + r} A{r},{r} 0 1 1 {cx},{cy - r}"


def path_length(d):
    """Length of a path made of M, H and V commands only."""
    x = y = length = 0.0
    for cmd, args in re.findall(r"([MHV])\s*([-\d.,\s]+)", d):
        nums = [float(n) for n in re.split(r"[,\s]+", args.strip()) if n]
        if cmd == "M":
            x, y = nums
        elif cmd == "H":
            length += abs(nums[0] - x)
            x = nums[0]
        else:
            length += abs(nums[0] - y)
            y = nums[0]
    return length


class Flows:
    """Dots that travel along paths at one speed and repeat on one period.

    Each path gets its own keyframes, so a long path and a short one move at the
    same speed and still restart together. Hidden under reduced motion."""

    def __init__(self, prefix, period, speed):
        self.prefix, self.period, self.speed = prefix, period, speed
        self.css, self.els = [], []

    def add(self, d, color, start, r=3.4):
        i = len(self.els)
        travel = min(92.0, 100 * path_length(d) / self.speed / self.period)
        name = f"{self.prefix}{i}"
        self.css.append(
            f"@keyframes {name}{{0%{{offset-distance:0%;opacity:0}}3%{{opacity:1}}"
            f"{travel - 3:.1f}%{{opacity:1}}{travel:.1f}%{{offset-distance:100%;opacity:0}}"
            f"100%{{offset-distance:100%;opacity:0}}}}")
        self.els.append(f'<circle class="flow" r="{r}" fill="{color}" style="offset-path:path(\'{d}\');'
                        f'animation:{name} {self.period}s linear {start:.2f}s infinite"/>')


def text_width(s, size):
    """Rough advance width: CJK at 1em, Latin at about 0.56em."""
    return sum(size if ord(ch) > 0x2E80 else size * 0.56 for ch in s)


def legend(items, x, y, t, note=None, width=960):
    """Swatch + name pairs in a row; the note sits at the right edge."""
    out, cx = [], x
    for color, name in items:
        out.append(f'<rect x="{cx}" y="{y - 11}" width="13" height="13" rx="3" fill="{color}"/>')
        out.append(text(cx + 19, y, name, 14, t["ink"], anchor="start"))
        cx += 19 + text_width(name, 14) + 20
    if note and cx + 8 > width - text_width(note, 13):  # too long: keep only the date
        note = re.split(r"・| · ", note)[-1]
    if note:
        out.append(text(width, y, note, 13, t["muted"], anchor="end"))
    return out


def hbar(x, y, w, h, r=4):
    """A horizontal bar, square at the baseline, rounded at the data end."""
    if w <= 0:
        return ""
    r = min(r, w, h / 2)
    return (f"M{x:.1f},{y:.1f}h{w - r:.1f}a{r},{r} 0 0 1 {r},{r}v{h - 2 * r:.1f}"
            f"a{r},{r} 0 0 1 {-r},{r}h{-(w - r):.1f}z")


def vbar(x, base, w, h, r=4):
    """A column, square at the baseline, rounded at the top."""
    if h <= 0:
        return ""
    r = min(r, h, w / 2)
    return (f"M{x:.1f},{base:.1f}v{-(h - r):.1f}a{r},{r} 0 0 1 {r},{-r}h{w - 2 * r:.1f}"
            f"a{r},{r} 0 0 1 {r},{r}v{h - r:.1f}z")


def stack(segments, scale, gap=2):
    """[(value, color)] → [(offset, length, color, is_last)] with a surface gap between fills."""
    out, pos = [], 0.0
    shown = [(v, c) for v, c in segments if v > 0]
    for i, (v, c) in enumerate(shown):
        full = v * scale
        last = i == len(shown) - 1
        out.append((pos, full - (gap if not last and full > gap + 1 else 0), c, last))
        pos += full
    return out


def branch_name(key, lang):
    return BRANCH[key][0 if lang == "zh" else 1]


# ---------------------------------------------------------------- 1. hero

def hero(t, term, lang):
    W, H = 960, 300
    foot = f"SINCE 1961　·　第 {term} 屆" if lang == "zh" else f"SINCE 1961  ·  {ordinal(term).upper()} TERM"
    out = [
        text(0, 128, "建中班聯", 84, t["ink"], cls="serif", anchor="start", weight=700, spacing=6, delay=0.0, anim="rise"),
        text(4, 176, "臺北市立建國高級中學班聯會", 20, t["ink"], cls="serif", anchor="start", spacing=2,
             delay=0.15, anim="rise"),
        text(4, 208, "Chien Kuo High School Student Council", 20, t["muted"], cls="serif", anchor="start",
             delay=0.3, anim="rise", extra=' font-style="italic"'),
        line("M4,240 H520", t["gold"], 2, delay=0.55, dur=1.1),
        # the inverted triangle of the school's badge
        f'<path class="pop" d="M528,234 h16 l-8,12 z" fill="{t["gold"]}" style="{at(1.55)}"/>',
        text(4, 280, foot, 13, t["muted"], spacing=2.5, anchor="start", delay=0.8, anim="rise"),
        line("M760,36 V284", t["rule"], 1, delay=0.5, dur=1.2),
    ]
    # 憲章第一條, set vertically, right column first
    cols = [(904, "本會為臺北市立建國高級中學"), (870, "代表會員全體之學生自治組織")]
    i = 0
    for x, col in cols:
        for j, ch in enumerate(col):
            out.append(text(x, 46 + j * 19.5, ch, 18, t["ink"], cls="serif", delay=0.9 + i * 0.045))
            i += 1
    if lang == "zh":
        for j, ch in enumerate("班聯會憲章第一條"):
            out.append(text(822, 176 + j * 15, ch, 12, t["muted"], delay=2.2 + j * 0.03))
        title = ("建中班聯 臺北市立建國高級中學班聯會 Chien Kuo High School Student Council。"
                 "憲章第一條：本會為臺北市立建國高級中學代表會員全體之學生自治組織。")
    else:
        out.append(text(826, 280, "CONSTITUTION · ARTICLE 1", 11, t["muted"], anchor="start", spacing=2,
                        delay=2.2, extra=' transform="rotate(-90 826 280)"'))
        title = ("建中班聯, Taipei Municipal Chien Kuo High School Student Council. Article 1 of its "
                 "Constitution, set vertically in Chinese: CKSC is the student self-governing organisation "
                 "that represents all members of Taipei Municipal Chien Kuo High School.")
    return svg(W, H, "\n".join(out), title, lang=lang)


# ---------------------------------------------------------------- 2. three branches

def branches(t, icons, lang):
    W, H = 960, 440
    cy, R = 200, 80
    zh = lang == "zh"
    L = dict(
        members="全體會員・建中在學學生" if zh else "Members: every Chien Kuo student",
        elect="普選正副主席" if zh else "elect the Chairman",
        classes="各班選出班代" if zh else "each class elects representatives",
        oversee="監督施政・審核預算" if zh else "Oversight · budgets",
        bills="提出法案與預算" if zh else "Bills and budgets",
        consent="同意評議委員人選" if zh else "Approves nominees",
        rules="統一解釋憲章與法律・裁判各部門行使職權之衝突" if zh else
        "Interprets the Constitution and laws, and rules on disputes between branches",
    )
    cols = [
        (170, "executive", branch_name("exec", lang), "行政 · EXECUTIVE" if zh else "EXECUTIVE", t["exec"]),
        (480, "assembly", branch_name("asm", lang), "立法 · LEGISLATIVE" if zh else "LEGISLATIVE", t["asm"]),
        (790, "judicial", branch_name("jud", lang), "司法 · JUDICIAL" if zh else "JUDICIAL", t["jud"]),
    ]
    pill_w = 300 if zh else 320
    out = [
        f'<rect class="fade" x="{480 - pill_w / 2}" y="18" width="{pill_w}" height="44" rx="22" fill="none" '
        f'stroke="{t["muted"]}" stroke-width="1.2" style="{at(0)}"/>',
        text(480, 46, L["members"], 17, t["ink"], delay=0.05),
        # members elect the chair and their class representatives
        line(f"M{480 - pill_w / 2},40 H170 V{cy - R - 6}", t["muted"], 1.4, delay=0.3, dur=0.8),
        arrow(170, cy - R - 2, "down", t["muted"], 1.0),
        text(245, 32, L["elect"], 14, t["muted"], delay=0.8),
        line(f"M480,62 V{cy - R - 6}", t["muted"], 1.4, delay=0.4, dur=0.6),
        arrow(480, cy - R - 2, "down", t["muted"], 0.95),
        text(492, 98, L["classes"], 14, t["muted"], anchor="start", delay=0.85),
    ]
    for k, (cx, key, name, role, color) in enumerate(cols):
        d = 0.5 + k * 0.2
        out += [
            f'<image class="pop" href="data:image/png;base64,{icons[key]}" x="{cx - 70}" y="{cy - 70}" '
            f'width="140" height="140" style="{at(d)}"/>',
            line(ring(cx, cy, R), color, 1.6, delay=d + 0.1, dur=1.1),
            text(cx, 318, name, 26 if zh else 23, t["ink"], cls="serif", weight=700, delay=d + 0.35, anim="rise"),
            text(cx, 346, role, 13, color, spacing=2, delay=d + 0.45, anim="rise"),
        ]
    out += [
        line("M392,178 H262", t["asm"], 1.6, delay=1.5, dur=0.6),
        arrow(254, 178, "left", t["asm"], 2.0),
        text(325, 165, L["oversee"], 14, t["asm"], delay=1.9),
        line("M258,222 H388", t["exec"], 1.6, delay=1.7, dur=0.6),
        arrow(396, 222, "right", t["exec"], 2.2),
        text(325, 244, L["bills"], 14, t["exec"], delay=2.1),
        line("M568,178 H698", t["asm"], 1.6, delay=1.9, dur=0.6),
        arrow(706, 178, "right", t["asm"], 2.4),
        text(637, 165, L["consent"], 14, t["asm"], delay=2.3),
        f'<circle class="pop" cx="790" cy="364" r="3.5" fill="{t["jud"]}" style="{at(2.5)}"/>',
        line("M790,364 V392 H170 V372", t["jud"], 1.6, delay=2.55, dur=1.0),
        line("M480,392 V372", t["jud"], 1.6, delay=3.0, dur=0.3),
        arrow(170, 362, "up", t["jud"], 3.45),
        arrow(480, 362, "up", t["jud"], 3.3),
        text(480, 424, L["rules"], 15, t["jud"], delay=3.4),
    ]
    # the constitution at work, on repeat: votes, oversight, consent, rulings
    f = Flows("b", period=7.5, speed=150)
    s = 3.8
    f.add(f"M{480 - pill_w / 2:g},40 H170 V{cy - R - 10}", t["muted"], s)
    f.add(f"M480,62 V{cy - R - 10}", t["muted"], s + 0.9)
    f.add("M392,178 H262", t["asm"], s + 1.6)
    f.add("M258,222 H388", t["exec"], s + 2.3)
    f.add("M568,178 H698", t["asm"], s + 3.0)
    f.add("M790,364 V392 H170 V374", t["jud"], s + 3.8)
    f.add("M790,364 V392 H480 V374", t["jud"], s + 3.8)
    title = ("班聯會三權分立：全體會員普選正副主席、各班選出班代；班代大會監督行政部門施政、審核預算，"
             "行政部門向班代大會提出法案與預算；班代大會同意評議委員人選；評議委員會統一解釋憲章與法律，"
             "裁判各部門行使職權之衝突。" if zh else
             "The three branches. Members elect the Chairman and each class elects representatives. "
             "The Student Council oversees the Executive Department and reviews its budgets; the Executive "
             "Department sends bills and budgets to the Student Council; the Student Council approves "
             "nominees to the Judicial Committee; the Judicial Committee interprets the Constitution and "
             "laws and rules on disputes between branches.")
    return svg(W, H, "\n".join(out + f.els), title, "\n".join(f.css), lang)


# ---------------------------------------------------------------- 3. executive department

def executive(t, lang):
    zh = lang == "zh"
    W = 960
    c = t["exec"]
    bw, gap, top = 126, 10, 252
    bh = 68 if zh else 84
    H = top + bh + 16
    x0 = (W - (len(DIVISIONS) * bw + (len(DIVISIONS) - 1) * gap)) / 2
    centers = [x0 + bw / 2 + i * (bw + gap) for i in range(len(DIVISIONS))]
    box = f'fill="{c}" fill-opacity=".07" stroke="{c}" stroke-width="1.4"'
    head_w = 220 if zh else 300
    out = [
        f'<rect class="pop" x="{480 - head_w / 2}" y="14" width="{head_w}" height="58" rx="12" {box} style="{at(0)}"/>',
        text(480, 51, "主席・副主席" if zh else "Chairman · Vice Chairman", 22 if zh else 20, t["ink"],
             cls="serif", weight=700, delay=0.1),
        line("M480,72 V228", c, 1.5, delay=0.45, dur=0.7),
        line("M480,134 H420", c, 1.4, delay=0.8, dur=0.35),
        line("M480,134 H540", c, 1.4, delay=0.8, dur=0.35),
        f'<rect class="pop" x="230" y="110" width="190" height="48" rx="10" {box} style="{at(1.0)}"/>',
        text(325, 141, "行政祕書" if zh else "Executive Secretary", 18 if zh else 16, t["ink"], cls="serif",
             weight=700, delay=1.05),
        f'<rect class="pop" x="540" y="110" width="190" height="48" rx="10" fill="none" stroke="{c}" '
        f'stroke-width="1.4" stroke-dasharray="5 4" style="{at(1.1)}"/>',
        text(635, 141, "選舉委員會" if zh else "Electoral Commission", 18 if zh else 16, t["ink"], cls="serif",
             weight=700, delay=1.15),
        text(635, 180, "相當股級之獨立機關" if zh else "Independent, at division level", 12, t["muted"], delay=1.3),
        line(f"M480,228 H{centers[0]:.0f}", c, 1.5, delay=1.15, dur=0.6),
        line(f"M480,228 H{centers[-1]:.0f}", c, 1.5, delay=1.15, dur=0.6),
    ]
    for i, (cx, (zh_name, en_name, zh_duty, en_duty)) in enumerate(zip(centers, DIVISIONS)):
        d = 1.5 + abs(i - 3) * 0.12
        info = zh_name == "資訊股"
        stroke = t["gold"] if info else c
        out += [
            line(f"M{cx:.0f},228 V{top}", c, 1.5, delay=d - 0.15, dur=0.2),
            f'<rect class="pop" x="{cx - bw / 2:.0f}" y="{top}" width="{bw}" height="{bh}" rx="10" '
            f'fill="{stroke}" fill-opacity="{".12" if info else ".07"}" stroke="{stroke}" '
            f'stroke-width="{2 if info else 1.4}" style="{at(d)}"/>',
        ]
        duty_fill = t["gold"] if info else t["muted"]
        if zh:
            out += [text(cx, top + 32, zh_name, 19, t["ink"], cls="serif", weight=700, delay=d + 0.05),
                    text(cx, top + 54, zh_duty, 13, duty_fill, delay=d + 0.1)]
        else:
            out += [text(cx, top + 28, en_name, 15, t["ink"], cls="serif", weight=700, delay=d + 0.05),
                    text(cx, top + 47, "Division", 13, t["ink"], cls="serif", delay=d + 0.05),
                    text(cx, top + 70, en_duty, 12, duty_fill, delay=d + 0.1)]
    # the Chairman's orders travel down the trunk together, then fan out to every unit
    f = Flows("e", period=5.5, speed=150)
    s = 2.6
    f.add("M480,72 V134 H420", c, s)
    f.add("M480,72 V134 H540", c, s)
    for cx in centers:
        f.add(f"M480,72 V228 H{cx:.0f} V{top - 2}", c, s)
    title = ("行政部門組織：主席、副主席之下設行政祕書與選舉委員會（相當股級之獨立機關），並設"
             + "、".join(d[0] for d in DIVISIONS) + "。" if zh else
             "Executive Department: under the Chairman and Vice Chairman sit the Executive Secretary, the "
             "Electoral Commission (independent, at division level) and seven divisions: "
             + ", ".join(d[1] for d in DIVISIONS[:-1]) + f" and {DIVISIONS[-1][1]}.")
    return svg(W, H, "\n".join(out + f.els), title, "\n".join(f.css), lang)


# ---------------------------------------------------------------- 4. timeline

def timeline_events(today, term):
    y1 = today.year
    return [
        (1961, ["由班長會議", "演變而來"], ["Grew out of the", "class leaders' meeting"]),
        (1973, ["第一次主席普選"], ["First direct", "election of Chairman"]),
        (1980, ["第一次社團聯展"], ["First club", "exhibition"]),
        (1987, ["首辦高中舞會", "解除髮禁"], ["First high-school dance;", "hair rules lifted"]),
        (1990, ["參與野百合學運"], ["Joined the Wild", "Lily movement"]),
        (2014, ["憲章公投", "複決通過"], ["Constitution approved", "by referendum"]),
        (2022, ["連署支持", "十八歲公民權"], ["Letter backing", "votes at 18"]),
        (y1, [f"第 {term} 屆"], [f"{ordinal(term)} term"]),
    ]


def timeline(t, today, term, lang):
    zh = lang == "zh"
    W, H = 960, 230
    y1 = today.year
    x0, x1, y0, base = 70, 890, 1961, 130
    events = timeline_events(today, term)
    draw_from, draw_dur = 0.2, 2.6
    out = [
        '<defs><linearGradient id="comet"><stop offset="0" stop-color="{0}" stop-opacity="0"/>'
        '<stop offset="1" stop-color="{0}"/></linearGradient></defs>'.format(t["gold"]),
        line(f"M{x0},{base} H{x1}", t["gold"], 2, delay=draw_from, dur=draw_dur, linear=True),
    ]
    for i, (year, zh_desc, en_desc) in enumerate(events):
        desc = zh_desc if zh else en_desc
        x = x0 + (year - y0) / (y1 - y0) * (x1 - x0)
        d = draw_from + draw_dur * (x - x0) / (x1 - x0)
        above = i % 2 == 0
        anchor = "start" if i == 0 else "end" if i == len(events) - 1 else "middle"
        tx = x - 6 if i == 0 else x + 6 if i == len(events) - 1 else x
        now = year == y1
        if above:
            ys, tick = [66, 86, 104], f"M{x:.1f},{base - 8} V{base - 17}"
        else:
            ys, tick = [166, 186, 204], f"M{x:.1f},{base + 8} V{base + 17}"
        out.append(line(tick, t["rule"], 1, delay=d, dur=0.2))
        out.append(text(tx, ys[0], str(year), 18, t["gold"] if now else t["ink"], cls="serif",
                        anchor=anchor, weight=700, delay=d + 0.05, anim="rise"))
        for k, s in enumerate(desc):
            out.append(text(tx, ys[1 + k], esc(s), 15 if zh else 14, t["muted"], anchor=anchor,
                            delay=d + 0.12, anim="rise"))
        if now:
            out.append(f'<circle class="pulse" cx="{x:.1f}" cy="{base}" r="6" fill="none" '
                       f'stroke="{t["gold"]}" stroke-width="1.5"/>')
            out.append(f'<circle class="pop" cx="{x:.1f}" cy="{base}" r="6.5" fill="{t["gold"]}" style="{at(d)}"/>')
        else:
            out.append(f'<circle class="pop" cx="{x:.1f}" cy="{base}" r="5" fill="{t["bg"]}" '
                       f'stroke="{t["gold"]}" stroke-width="2" style="{at(d)}"/>')
    # a light runs from 1961 to now, again and again
    out.append(f'<g class="flow" style="offset-path:path(\'M{x0},{base} H{x1 - 8}\');offset-rotate:auto;'
               f'animation:comet 6.5s cubic-bezier(.45,0,.55,1) 3.2s infinite">'
               f'<rect x="-46" y="-1.5" width="46" height="3" rx="1.5" fill="url(#comet)"/>'
               f'<circle r="2.6" fill="{t["gold"]}"/></g>')
    css = ("@keyframes comet{0%{offset-distance:0%;opacity:0}6%{opacity:1}52%{opacity:1}"
           "58%{offset-distance:100%;opacity:0}100%{offset-distance:100%;opacity:0}}")
    title = ("班聯會大事記：" + "；".join(f"{y} {''.join(zd)}" for y, zd, _ in events) + "。" if zh else
             "Timeline: " + "; ".join(f"{y} {' '.join(ed)}" for y, _, ed in events) + ".")
    return svg(W, H, "\n".join(out), esc(title), css, lang)


# ---------------------------------------------------------------- 5. documents per term

def docs_chart(t, stats, lang):
    zh = lang == "zh"
    rows = stats["documents"]
    W = 960
    top, pitch, bh = 62, 46, 24
    x0, plot = 160, 670
    H = top + pitch * len(rows) + 34
    vmax = max(r["total"] for r in rows)
    nice = next(n for n in (100, 200, 250, 500, 1000, 2000, 5000) if n >= vmax * 1.02)
    step = nice / 5 if nice % 5 == 0 else nice / 4
    scale = plot / nice
    items = [(t["mexec"], branch_name("exec", lang)), (t["masm"], branch_name("asm", lang)),
             (t["mjud"], branch_name("jud", lang))]
    if any(r["other"] for r in rows):
        items.append((t["moff"], "其他" if zh else "Other"))
    note = (f"公開公文・統計至 {date_text(stats['fetched'], lang, True)}" if zh else
            f"Public documents · as of {date_text(stats['fetched'], lang, True)}")
    out = legend(items, 0, 22, t, note=note)
    axis_y = top + pitch * len(rows) - 6
    v = 0
    while v <= nice + 0.1:
        x = x0 + v * scale
        out.append(f'<path d="M{x:.1f},{top - 14} V{axis_y}" stroke="{t["rule"]}" stroke-width="1"/>')
        out.append(text(x, axis_y + 20, f"{v:g}", 13, t["muted"], cls="sans num"))
        v += step
    for i, r in enumerate(rows):
        y = top + i * pitch
        cy = y + bh / 2
        d = 0.15 + i * 0.09
        out.append(text(0, cy - 1, r["reign"], 16, t["ink"], cls="sans num", anchor="start", weight=600))
        out.append(text(0, cy + 17, reign_months(r["reign"], lang), 12.5, t["muted"], cls="sans num", anchor="start"))
        segs = stack([(r["exec"], t["mexec"]), (r["asm"], t["masm"]), (r["jud"], t["mjud"]),
                      (r["other"], t["moff"])], scale)
        bar = "".join(f'<path d="{hbar(x0 + o, y, w, bh, 4 if last else 0)}" fill="{c}"/>' for o, w, c, last in segs)
        out.append(f'<g class="growx" style="{at(d)}">{bar}</g>')
        end = x0 + r["total"] * scale
        out.append(text(end + 10, cy + 5, str(r["total"]), 15, t["ink"], cls="sans num", anchor="start",
                        weight=600, delay=d + 0.6))
        if r["reign"] == stats["current"]:
            out.append(text(end + 22 + 9 * len(str(r["total"])), cy + 5, "進行中" if zh else "in progress",
                            13, t["muted"], anchor="start", delay=d + 0.7))
            out.append(f'<circle class="pulse" cx="{end - 6:.1f}" cy="{cy}" r="5" fill="none" '
                       f'stroke="{t["ink"]}" stroke-width="1.5" style="animation-delay:{d + 1:.2f}s"/>')
    if zh:
        title = "各期間公開公文數：" + "；".join(
            f"{r['reign']} 共 {r['total']} 份（行政部門 {r['exec']}、班代大會 {r['asm']}、評議委員會 {r['jud']}）"
            for r in rows) + "。"
    else:
        title = "Public documents per period: " + "; ".join(
            f"{r['reign']}, {r['total']} (Executive Department {r['exec']}, Student Council {r['asm']}, "
            f"Judicial Committee {r['jud']})" for r in rows) + "."
    return svg(W, H, "\n".join(out), title, lang=lang)


# ---------------------------------------------------------------- 6. legislation by category

def category_counts(laws):
    by_cat = {}
    for l in laws:
        cur, off = by_cat.get(l["category"], (0, 0))
        by_cat[l["category"]] = (cur + (l["status"] != FROZEN), off + (l["status"] == FROZEN))
    return by_cat


def category_name(cat, lang):
    if lang == "zh":
        return cat
    return re.sub(r"(?<!^)(?=[A-Z])", " ", CATEGORY[cat][0])


def laws_chart(t, stats, lang):
    zh = lang == "zh"
    laws = stats["legislation"]
    by_cat = category_counts(laws)
    W = 960
    x0 = 170 if zh else 214
    plot, bh, pitch = 960 - x0 - 150, 20, 32
    vmax = max(a + b for a, b in by_cat.values())
    scale = plot / vmax
    frozen = "凍結或失效" if zh else "Frozen or void"
    note = (f"共 {len(laws)} 部・統計至 {date_text(stats['fetched'], lang, True)}" if zh else
            f"{len(laws)} in all · as of {date_text(stats['fetched'], lang, True)}")
    out = legend([(t["m" + b], branch_name(b, lang)) for b in BRANCH] + [(t["moff"], frozen)], 0, 22, t, note=note)
    y, k = 52, 0
    for header, cats in LAW_GROUPS:
        if header:
            n = sum(sum(by_cat.get(c, (0, 0))) for c in cats)
            y += 10
            label = f"{TYPE[header][0]}・{n} 部" if zh else f"{TYPE[header][1]} · {n}"
            out.append(text(0, y + 12, label, 14, t["muted"], anchor="start", weight=600))
            out.append(f'<path d="M{x0},{y + 7} H{W}" stroke="{t["rule"]}" stroke-width="1"/>')
            y += 24
        for cat in cats:
            cur, off = by_cat.get(cat, (0, 0))
            color = t["m" + CATEGORY[cat][1]]
            d = 0.15 + k * 0.07
            out.append(text(x0 - 14, y + 15, category_name(cat, lang), 15, t["ink"], anchor="end"))
            segs = stack([(cur, color), (off, t["moff"])], scale)
            bar = "".join(f'<path d="{hbar(x0 + o, y, w, bh, 4 if last else 0)}" fill="{c}"/>'
                          for o, w, c, last in segs)
            out.append(f'<g class="growx" style="{at(d)}">{bar}</g>')
            out.append(text(x0 + (cur + off) * scale + 10, y + 15, str(cur + off), 15, t["ink"],
                            cls="sans num", anchor="start", weight=600, delay=d + 0.55))
            y += pitch
            k += 1
    n_frozen = sum(off for _, off in by_cat.values())
    if zh:
        title = (f"法令體系，共 {len(laws)} 部，其中 {n_frozen} 部凍結或失效："
                 + "；".join(f"{c} {sum(by_cat.get(c, (0, 0)))} 部" for _, cs in LAW_GROUPS for c in cs) + "。")
    else:
        title = (f"Legislation by category: {len(laws)} in all, {n_frozen} frozen or void. "
                 + "; ".join(f"{category_name(c, lang)} {sum(by_cat.get(c, (0, 0)))}"
                             for _, cs in LAW_GROUPS for c in cs) + ".")
    return svg(W, y + 6, "\n".join(out), title, lang=lang)


# ---------------------------------------------------------------- 7. legislation enacted per year

def enacted_counts(laws, today):
    years = list(range(min(int(l["enacted"][:4]) for l in laws), today.year + 1))
    counts = {y: {b: 0 for b in BRANCH} for y in years}
    for l in laws:
        counts[int(l["enacted"][:4])][CATEGORY[l["category"]][1]] += 1
    return years, counts


def enacted_chart(t, stats, today, lang):
    zh = lang == "zh"
    years, counts = enacted_counts(stats["legislation"], today)
    W, top, plot_h = 960, 58, 200
    base = top + plot_h
    H = base + 42
    x0, x1 = 40, 950
    slot = (x1 - x0) / len(years)
    vmax = max(sum(c.values()) for c in counts.values())
    nice = next(n for n in (4, 5, 10, 15, 20, 25, 30, 40, 50, 100) if n >= vmax)
    step = 5 if nice >= 15 else 2 if nice >= 8 else 1
    scale = plot_h / nice
    note = (f"依制定年份・統計至 {date_text(stats['fetched'], lang, True)}" if zh else
            f"By year enacted · as of {date_text(stats['fetched'], lang, True)}")
    out = legend([(t["m" + b], branch_name(b, lang)) for b in BRANCH], 0, 22, t, note=note)
    v = 0
    while v <= nice:
        y = base - v * scale
        out.append(f'<path d="M{x0 - 4},{y:.1f} H{x1}" stroke="{t["rule"]}" stroke-width="1"/>')
        out.append(text(x0 - 12, y + 4, str(v), 13, t["muted"], cls="sans num", anchor="end"))
        v += step
    for i, year in enumerate(years):
        cx = x0 + slot * (i + 0.5)
        total = sum(counts[year].values())
        d = 0.15 + i * 0.06
        segs = stack([(counts[year][b], t["m" + b]) for b in BRANCH], scale)
        col = "".join(f'<path d="{vbar(cx - 12, base - o, 24, h, 4 if last else 0)}" fill="{c}"/>'
                      for o, h, c, last in segs)
        if col:
            out.append(f'<g class="growy" style="{at(d)}">{col}</g>')
            out.append(text(cx, base - total * scale - 8, str(total), 14, t["ink"], cls="sans num",
                            weight=600, delay=d + 0.55))
        out.append(text(cx, base + 22, str(year), 13, t["muted"] if total else t["rule"], cls="sans num"))
        if year == today.year:
            out.append(text(cx, base + 38, "進行中" if zh else "so far", 12, t["muted"]))
    nz = [y for y in years if sum(counts[y].values())]
    title = ("每年制定的法令：" + "；".join(f"{y} 年 {sum(counts[y].values())} 部" for y in nz) + "。" if zh else
             "Legislation enacted per year: " + "; ".join(f"{y}, {sum(counts[y].values())}" for y in nz) + ".")
    return svg(W, H, "\n".join(out), title, lang=lang)


# ---------------------------------------------------------------- 8. longest legislation

def longest(laws, n=10):
    return sorted(laws, key=lambda l: (-l["articles"], l["id"]))[:n]


def articles_chart(t, stats, lang):
    zh = lang == "zh"
    laws = longest(stats["legislation"])
    W, top, pitch, bh = 960, 50, 32, 20
    x0 = 270 if zh else 400
    plot = 960 - x0 - 60
    H = top + pitch * len(laws) + 4
    scale = plot / laws[0]["articles"]
    frozen = "凍結或失效" if zh else "Frozen or void"
    note = (f"依條數・統計至 {date_text(stats['fetched'], lang, True)}" if zh else
            f"By number of articles · as of {date_text(stats['fetched'], lang, True)}")
    out = legend([(t["m" + b], branch_name(b, lang)) for b in BRANCH] + [(t["moff"], frozen)], 0, 22, t, note=note)
    for i, l in enumerate(laws):
        y = top + i * pitch
        d = 0.15 + i * 0.07
        name = esc(law_title(l, lang))
        is_frozen = l["status"] == FROZEN
        label = (f'{name}<tspan fill="{t["muted"]}" font-size="13">{"　" if zh else "  "}{frozen}</tspan>'
                 if is_frozen else name)
        out.append(text(x0 - 14, y + 15, label, 15, t["ink"], anchor="end"))
        color = t["moff"] if is_frozen else t["m" + CATEGORY[l["category"]][1]]
        out.append(f'<path class="growx" d="{hbar(x0, y, l["articles"] * scale, bh)}" fill="{color}" '
                   f'style="{at(d)}"/>')
        out.append(text(x0 + l["articles"] * scale + 10, y + 15, str(l["articles"]), 15, t["ink"],
                        cls="sans num", anchor="start", weight=600, delay=d + 0.55))
    title = (f"條文最多的 {len(laws)} 部法令：" + "；".join(f"{law_title(l, lang)} {l['articles']} 條" for l in laws) + "。"
             if zh else f"The {len(laws)} longest pieces of legislation by articles: "
             + "; ".join(f"{law_title(l, lang)}, {l['articles']}" for l in laws) + ".")
    return svg(W, H, "\n".join(out), esc(title), lang=lang)


# ---------------------------------------------------------------- phone layouts
#
# GitHub scales an image to the width of its column, so a 960-wide chart drops to
# about 5 px text on a phone. Below 768 px a <picture> source swaps in these
# 480-wide layouts instead. One file serves both themes: it is drawn in the light
# palette, and a prefers-color-scheme rule maps each light colour to its dark twin.

NW = 480
NARROW_MEDIA = "(max-width: 767px)"


def self_themed(svg_text):
    rules, seen = [], set()
    for key, light in THEMES["light"].items():
        if light in seen:
            continue
        seen.add(light)
        dark = THEMES["dark"][key]
        rules += [f'[{p}="{light}"]{{{p}:{dark}}}' for p in ("fill", "stroke", "stop-color")]
    css = "@media (prefers-color-scheme:dark){" + "".join(rules) + "}"
    return svg_text.replace("</style>", css + "</style>", 1)


def legend_rows(items, t, y=22, size=15):
    """Swatch + name pairs that wrap onto a new row when the width runs out."""
    out, cx = [], 0.0
    for color, name in items:
        w = 19 + text_width(name, size)
        if cx and cx + w > NW:
            cx, y = 0.0, y + 26
        out.append(f'<rect x="{cx:.1f}" y="{y - 11}" width="13" height="13" rx="3" fill="{color}"/>')
        out.append(text(cx + 19, y, name, size, t["ink"], anchor="start"))
        cx += w + 18
    return out, y


def hero_narrow(t, term, lang, title):
    W, H = NW, 284
    zh = lang == "zh"
    foot = f"SINCE 1961　·　第 {term} 屆" if zh else f"SINCE 1961  ·  {ordinal(term).upper()} TERM"
    out = [
        text(0, 92, "建中班聯", 72, t["ink"], cls="serif", anchor="start", weight=700, spacing=4, delay=0.0, anim="rise"),
        text(2, 134, "臺北市立建國高級中學班聯會", 18, t["ink"], cls="serif", anchor="start", spacing=1,
             delay=0.15, anim="rise"),
        text(2, 164, "Chien Kuo High School Student Council", 16, t["muted"], cls="serif", anchor="start",
             delay=0.3, anim="rise", extra=' font-style="italic"'),
        line("M2,198 H300", t["gold"], 2, delay=0.55, dur=1.1),
        f'<path class="pop" d="M306,192 h14 l-7,11 z" fill="{t["gold"]}" style="{at(1.55)}"/>',
        text(2, 240, foot, 14, t["muted"], spacing=2, anchor="start", delay=0.8, anim="rise"),
        line("M372,24 V268", t["rule"], 1, delay=0.5, dur=1.2),
    ]
    i = 0
    for x, col in ((454, "本會為臺北市立建國高級中學"), (426, "代表會員全體之學生自治組織")):
        for j, ch in enumerate(col):
            out.append(text(x, 40 + j * 18.5, ch, 17, t["ink"], cls="serif", delay=0.9 + i * 0.045))
            i += 1
    if zh:
        for j, ch in enumerate("班聯會憲章第一條"):
            out.append(text(396, 160 + j * 14.5, ch, 13, t["muted"], delay=2.2 + j * 0.03))
    else:
        out.append(text(400, 262, "CONSTITUTION · ARTICLE 1", 12, t["muted"], anchor="start", spacing=1.5,
                        delay=2.2, extra=' transform="rotate(-90 400 262)"'))
    return svg(W, H, "\n".join(out), title, lang=lang)


def branches_narrow(t, icons, lang, title):
    """The three branches stacked, with the same relations drawn between them."""
    zh = lang == "zh"
    cx, R = 240, 50
    rows = [(150, "executive", "exec"), (410, "assembly", "asm"), (670, "judicial", "jud")]
    role = {"exec": "行政 · EXECUTIVE" if zh else "EXECUTIVE", "asm": "立法 · LEGISLATIVE" if zh else "LEGISLATIVE",
            "jud": "司法 · JUDICIAL" if zh else "JUDICIAL"}
    out = [
        f'<rect class="fade" x="90" y="12" width="300" height="44" rx="22" fill="none" stroke="{t["muted"]}" '
        f'stroke-width="1.2" style="{at(0)}"/>',
        text(240, 40, "全體會員・建中在學學生" if zh else "Members: every student", 17, t["ink"], delay=0.05),
        line(f"M{cx},56 V{rows[0][0] - R - 8}", t["muted"], 1.4, delay=0.3, dur=0.4),
        arrow(cx, rows[0][0] - R - 2, "down", t["muted"], 0.7),
        text(228, 82, "普選正副主席" if zh else "elect the Chairman", 15, t["muted"], anchor="end", delay=0.6),
        line(f"M390,34 H452 V{rows[1][0]} H{cx + R + 8}", t["muted"], 1.4, delay=0.4, dur=1.2),
        arrow(cx + R + 2, rows[1][0], "left", t["muted"], 1.6),
    ]
    reps = ["各班選出班代"] if zh else ["each class elects", "representatives"]
    for k, s in enumerate(reps):
        out.append(text(444, 82 + k * 18, s, 15, t["muted"], anchor="end", delay=0.9))
    for k, (cy, key, b) in enumerate(rows):
        d = 0.5 + k * 0.45
        color = t[b]
        out += [
            f'<image class="pop" href="data:image/png;base64,{icons[key]}" x="{cx - 44}" y="{cy - 44}" '
            f'width="88" height="88" style="{at(d)}"/>',
            line(ring(cx, cy, R), color, 1.6, delay=d + 0.1, dur=1.1),
            text(cx, cy + R + 32, branch_name(b, lang), 24 if zh else 22, t["ink"], cls="serif", weight=700,
                 delay=d + 0.35, anim="rise"),
            text(cx, cy + R + 54, role[b], 14, color, spacing=2, delay=d + 0.45, anim="rise"),
        ]
    e, a, j = (r[0] for r in rows)
    out += [
        # oversight up, bills down, between the Executive Department and the Student Council
        line(f"M228,{a - R - 6} V{e + R + 72}", t["asm"], 1.6, delay=1.7, dur=0.5),
        arrow(228, e + R + 66, "up", t["asm"], 2.15),
        text(216, (e + a) / 2 + 20, "監督施政・審核預算" if zh else "Oversight · budgets", 15, t["asm"],
             anchor="end", delay=2.0),
        line(f"M252,{e + R + 68} V{a - R - 10}", t["exec"], 1.6, delay=1.9, dur=0.5),
        arrow(252, a - R - 4, "down", t["exec"], 2.35),
        text(264, (e + a) / 2 + 20, "提出法案與預算" if zh else "Bills and budgets", 15, t["exec"],
             anchor="start", delay=2.2),
        # consent down to the Judicial Committee
        line(f"M{cx},{a + R + 66} V{j - R - 10}", t["asm"], 1.6, delay=2.4, dur=0.5),
        arrow(cx, j - R - 4, "down", t["asm"], 2.85),
        text(252, (a + j) / 2 + 30, "同意評議委員人選" if zh else "Approves nominees", 15, t["asm"],
             anchor="start", delay=2.7),
        # rulings back up to both
        f'<circle class="pop" cx="{cx - R - 6}" cy="{j}" r="3.5" fill="{t["jud"]}" style="{at(3.0)}"/>',
        line(f"M{cx - R - 6},{j} H30 V{e} H{cx - R - 10}", t["jud"], 1.6, delay=3.05, dur=1.1),
        line(f"M30,{a} H{cx - R - 10}", t["jud"], 1.6, delay=3.5, dur=0.3),
        arrow(cx - R - 2, e, "right", t["jud"], 4.0),
        arrow(cx - R - 2, a, "right", t["jud"], 3.75),
    ]
    rules = (["統一解釋憲章與法律", "裁判各部門行使職權之衝突"] if zh else
             ["Interprets the Constitution and laws,", "and rules on disputes between branches"])
    for k, s in enumerate(rules):
        out.append(text(cx, j + R + 96 + k * 22, s, 15, t["jud"], delay=3.9))
    f = Flows("bn", period=7.5, speed=150)
    s0 = 4.2
    f.add(f"M{cx},56 V{e - R - 10}", t["muted"], s0)
    f.add(f"M390,34 H452 V{a} H{cx + R + 10}", t["muted"], s0 + 0.6)
    f.add(f"M228,{a - R - 6} V{e + R + 70}", t["asm"], s0 + 1.8)
    f.add(f"M252,{e + R + 68} V{a - R - 8}", t["exec"], s0 + 2.4)
    f.add(f"M{cx},{a + R + 66} V{j - R - 8}", t["asm"], s0 + 3.0)
    f.add(f"M{cx - R - 6},{j} H30 V{e} H{cx - R - 8}", t["jud"], s0 + 3.6)
    f.add(f"M{cx - R - 6},{j} H30 V{a} H{cx - R - 8}", t["jud"], s0 + 3.6)
    return svg(NW, j + R + 132, "\n".join(out + f.els), title, "\n".join(f.css), lang)


def executive_narrow(t, lang, title):
    """The Chairman, then the two offices, then the divisions in two columns on one spine."""
    zh = lang == "zh"
    c = t["exec"]
    box = f'fill="{c}" fill-opacity=".07" stroke="{c}" stroke-width="1.4"'
    bw, bh, gx = 212, 64, (16, 252)
    out = [
        f'<rect class="pop" x="90" y="12" width="300" height="52" rx="12" {box} style="{at(0)}"/>',
        text(240, 46, "主席・副主席" if zh else "Chairman · Vice Chairman", 22 if zh else 18, t["ink"],
             cls="serif", weight=700, delay=0.1),
        f'<rect class="pop" x="{gx[0]}" y="96" width="{bw}" height="52" rx="10" {box} style="{at(0.9)}"/>',
        text(gx[0] + bw / 2, 128, "行政祕書" if zh else "Executive Secretary", 18 if zh else 16, t["ink"],
             cls="serif", weight=700, delay=0.95),
        f'<rect class="pop" x="{gx[1]}" y="96" width="{bw}" height="52" rx="10" fill="none" stroke="{c}" '
        f'stroke-width="1.4" stroke-dasharray="5 4" style="{at(1.0)}"/>',
        text(gx[1] + bw / 2, 128, "選舉委員會" if zh else "Electoral Commission", 18 if zh else 16, t["ink"],
             cls="serif", weight=700, delay=1.05),
        text(gx[1] + bw / 2, 170, "相當股級之獨立機關" if zh else "Independent, division level", 14, t["muted"],
             delay=1.2),
        line(f"M240,122 H{gx[0] + bw}", c, 1.4, delay=0.75, dur=0.2),
        line(f"M240,122 H{gx[1]}", c, 1.4, delay=0.75, dur=0.2),
    ]
    spots = [(gx[i % 2], 196 + (i // 2) * 80) for i in range(len(DIVISIONS) - 1)]
    spots.append((240 - bw / 2, 196 + 3 * 80))  # 資訊股 closes the spine
    out.insert(2, line(f"M240,64 V{spots[-1][1]}", c, 1.5, delay=0.4, dur=1.4))
    f = Flows("en", period=5.5, speed=150)
    f.add(f"M240,64 V122 H{gx[0] + bw + 2}", c, 3.0)
    f.add(f"M240,64 V122 H{gx[1] - 2}", c, 3.0)
    for i, ((x, y), (zh_name, en_name, zh_duty, en_duty)) in enumerate(zip(spots, DIVISIONS)):
        d = 1.3 + i * 0.12
        info = zh_name == "資訊股"
        stroke = t["gold"] if info else c
        if not info:
            edge = x + bw if x == gx[0] else x
            out.append(line(f"M240,{y + bh / 2} H{edge}", c, 1.4, delay=d - 0.1, dur=0.15))
            f.add(f"M240,64 V{y + bh / 2} H{edge + (2 if x == gx[0] else -2)}", c, 3.0)
        else:
            f.add(f"M240,64 V{y - 2}", c, 3.0)
        out += [
            f'<rect class="pop" x="{x:.0f}" y="{y}" width="{bw}" height="{bh}" rx="10" fill="{stroke}" '
            f'fill-opacity="{".12" if info else ".07"}" stroke="{stroke}" stroke-width="{2 if info else 1.4}" '
            f'style="{at(d)}"/>',
            text(x + bw / 2, y + 28, zh_name if zh else f"{en_name} Division", 19 if zh else 15, t["ink"],
                 cls="serif", weight=700, delay=d + 0.05),
            text(x + bw / 2, y + 50, zh_duty if zh else en_duty, 14, t["gold"] if info else t["muted"],
                 delay=d + 0.1),
        ]
    return svg(NW, spots[-1][1] + bh + 14, "\n".join(out + f.els), title, "\n".join(f.css), lang)


def timeline_narrow(t, today, term, lang, title):
    """The timeline turned upright: evenly spaced, years on the left."""
    zh = lang == "zh"
    events = timeline_events(today, term)
    lx, top, pitch = 92, 34, 66
    bottom = top + pitch * (len(events) - 1)
    run = bottom - top + 32
    draw_from, draw_dur = 0.2, 2.6
    out = [
        '<defs><linearGradient id="comet"><stop offset="0" stop-color="{0}" stop-opacity="0"/>'
        '<stop offset="1" stop-color="{0}"/></linearGradient></defs>'.format(t["gold"]),
        line(f"M{lx},{top - 16} V{bottom + 16}", t["gold"], 2, delay=draw_from, dur=draw_dur, linear=True),
    ]
    for i, (year, zh_desc, en_desc) in enumerate(events):
        y = top + i * pitch
        d = draw_from + draw_dur * (16 + i * pitch) / run
        now = year == today.year
        out.append(text(lx - 20, y + 6, str(year), 19, t["gold"] if now else t["ink"], cls="serif",
                        anchor="end", weight=700, delay=d + 0.05, anim="rise"))
        for k, s in enumerate(["".join(zh_desc)] if zh else en_desc):
            out.append(text(lx + 22, y + 6 + k * 21, esc(s), 15, t["muted"], anchor="start",
                            delay=d + 0.12, anim="rise"))
        if now:
            out.append(f'<circle class="pulse" cx="{lx}" cy="{y}" r="6" fill="none" stroke="{t["gold"]}" '
                       f'stroke-width="1.5"/>')
            out.append(f'<circle class="pop" cx="{lx}" cy="{y}" r="6.5" fill="{t["gold"]}" style="{at(d)}"/>')
        else:
            out.append(f'<circle class="pop" cx="{lx}" cy="{y}" r="5" fill="{t["bg"]}" stroke="{t["gold"]}" '
                       f'stroke-width="2" style="{at(d)}"/>')
    out.append(f'<g class="flow" style="offset-path:path(\'M{lx},{top - 16} V{bottom + 8}\');offset-rotate:auto;'
               f'animation:comet 6.5s cubic-bezier(.45,0,.55,1) 3.2s infinite">'
               f'<rect x="-46" y="-1.5" width="46" height="3" rx="1.5" fill="url(#comet)"/>'
               f'<circle r="2.6" fill="{t["gold"]}"/></g>')
    css = ("@keyframes comet{0%{offset-distance:0%;opacity:0}6%{opacity:1}52%{opacity:1}"
           "58%{offset-distance:100%;opacity:0}100%{offset-distance:100%;opacity:0}}")
    return svg(NW, bottom + 44, "\n".join(out), title, css, lang)


def bars_narrow(rows, t, y, scale, pitch=54, bh=18):
    """Rows of (label, [(value, color)], total): the label sits above its bar."""
    out = []
    for i, (label, segments, total) in enumerate(rows):
        d = 0.15 + i * 0.07
        out.append(text(0, y + 20, label, 15, t["ink"], anchor="start"))
        segs = stack(segments, scale)
        bar = "".join(f'<path d="{hbar(o, y + 28, w, bh, 4 if last else 0)}" fill="{c}"/>' for o, w, c, last in segs)
        out.append(f'<g class="growx" style="{at(d)}">{bar}</g>')
        out.append(text(total * scale + 8, y + 42, str(total), 15, t["ink"], cls="sans num", anchor="start",
                        weight=600, delay=d + 0.55))
        y += pitch
    return out, y


def chart_head(items, note, t):
    out, y = legend_rows(items, t)
    out.append(text(0, y + 28, note, 14, t["muted"], anchor="start"))
    return out, y + 28


def docs_narrow(t, stats, lang, title):
    zh = lang == "zh"
    rows = stats["documents"]
    items = [(t["m" + b], branch_name(b, lang)) for b in ("exec", "asm", "jud")]
    if any(r["other"] for r in rows):
        items.append((t["moff"], "其他" if zh else "Other"))
    when = date_text(stats["fetched"], lang, True)
    out, y = chart_head(items, f"公開公文・統計至 {when}" if zh else f"Public documents · as of {when}", t)
    top, pitch, bh = y + 44, 68, 22
    scale = (NW - 52) / max(r["total"] for r in rows)
    for i, r in enumerate(rows):
        y0 = top + i * pitch
        d = 0.15 + i * 0.09
        sub = reign_months(r["reign"], lang)
        now = r["reign"] == stats["current"]
        if now:
            sub += "・進行中" if zh else " · in progress"
        out.append(text(0, y0, f'{r["reign"]}<tspan dx="10" font-size="14" font-weight="400" '
                               f'fill="{t["muted"]}">{sub}</tspan>', 17, t["ink"], cls="sans num",
                        anchor="start", weight=600))
        segs = stack([(r["exec"], t["mexec"]), (r["asm"], t["masm"]), (r["jud"], t["mjud"]),
                      (r["other"], t["moff"])], scale)
        bar = "".join(f'<path d="{hbar(o, y0 + 10, w, bh, 4 if last else 0)}" fill="{c}"/>' for o, w, c, last in segs)
        out.append(f'<g class="growx" style="{at(d)}">{bar}</g>')
        end = r["total"] * scale
        out.append(text(end + 8, y0 + 27, str(r["total"]), 16, t["ink"], cls="sans num", anchor="start",
                        weight=600, delay=d + 0.6))
        if now:
            out.append(f'<circle class="pulse" cx="{end - 6:.1f}" cy="{y0 + 21}" r="5" fill="none" '
                       f'stroke="{t["ink"]}" stroke-width="1.5" style="animation-delay:{d + 1:.2f}s"/>')
    return svg(NW, top + pitch * (len(rows) - 1) + 44, "\n".join(out), title, lang=lang)


def laws_narrow(t, stats, lang, title):
    zh = lang == "zh"
    laws = stats["legislation"]
    by_cat = category_counts(laws)
    when = date_text(stats["fetched"], lang, True)
    items = [(t["m" + b], branch_name(b, lang)) for b in BRANCH] + [(t["moff"], "凍結或失效" if zh else "Frozen or void")]
    out, y = chart_head(items, f"共 {len(laws)} 部・統計至 {when}" if zh else f"{len(laws)} in all · as of {when}", t)
    y += 14
    scale = (NW - 40) / max(a + b for a, b in by_cat.values())
    for header, cats in LAW_GROUPS:
        if header:
            n = sum(sum(by_cat.get(c, (0, 0))) for c in cats)
            out.append(text(0, y + 30, f"{TYPE[header][0]}・{n} 部" if zh else f"{TYPE[header][1]} · {n}", 15,
                            t["muted"], anchor="start", weight=600))
            out.append(f'<path d="M0,{y + 40} H{NW}" stroke="{t["rule"]}" stroke-width="1"/>')
            y += 44
        rows = []
        for c in cats:
            cur, off = by_cat.get(c, (0, 0))
            rows.append((category_name(c, lang), [(cur, t["m" + CATEGORY[c][1]]), (off, t["moff"])], cur + off))
        part, y = bars_narrow(rows, t, y, scale)
        out += part
    return svg(NW, y + 4, "\n".join(out), title, lang=lang)


def articles_narrow(t, stats, lang, title):
    zh = lang == "zh"
    laws = longest(stats["legislation"])
    when = date_text(stats["fetched"], lang, True)
    frozen = "凍結或失效" if zh else "Frozen or void"
    items = [(t["m" + b], branch_name(b, lang)) for b in BRANCH] + [(t["moff"], frozen)]
    out, y = chart_head(items, f"依條數・統計至 {when}" if zh else f"By articles · as of {when}", t)
    rows = []
    for l in laws:
        off = l["status"] == FROZEN
        name = esc(law_title(l, lang))
        label = (f'{name}<tspan dx="8" fill="{t["muted"]}" font-size="13">{frozen}</tspan>' if off else name)
        rows.append((label, [(l["articles"], t["moff"] if off else t["m" + CATEGORY[l["category"]][1]])],
                     l["articles"]))
    part, y = bars_narrow(rows, t, y + 4, (NW - 44) / laws[0]["articles"])
    return svg(NW, y + 4, "\n".join(out + part), title, lang=lang)


def enacted_narrow(t, stats, today, lang, title):
    zh = lang == "zh"
    years, counts = enacted_counts(stats["legislation"], today)
    when = date_text(stats["fetched"], lang, True)
    out, y = chart_head([(t["m" + b], branch_name(b, lang)) for b in BRANCH],
                        f"依制定年份・統計至 {when}" if zh else f"By year enacted · as of {when}", t)
    top, plot_h = y + 40, 190
    base = top + plot_h
    x0 = 30
    slot = (NW - x0) / len(years)
    vmax = max(sum(c.values()) for c in counts.values())
    nice = next(n for n in (4, 5, 10, 15, 20, 25, 30, 40, 50, 100) if n >= vmax)
    step = 5 if nice >= 15 else 2 if nice >= 8 else 1
    scale = plot_h / nice
    v = 0
    while v <= nice:
        gy = base - v * scale
        out.append(f'<path d="M{x0 - 4},{gy:.1f} H{NW}" stroke="{t["rule"]}" stroke-width="1"/>')
        out.append(text(x0 - 10, gy + 5, str(v), 14, t["muted"], cls="sans num", anchor="end"))
        v += step
    bw = min(20, slot * 0.62)
    for i, year in enumerate(years):
        cx = x0 + slot * (i + 0.5)
        total = sum(counts[year].values())
        d = 0.15 + i * 0.06
        segs = stack([(counts[year][b], t["m" + b]) for b in BRANCH], scale)
        col = "".join(f'<path d="{vbar(cx - bw / 2, base - o, bw, h, 4 if last else 0)}" fill="{c}"/>'
                      for o, h, c, last in segs)
        if col:
            out.append(f'<g class="growy" style="{at(d)}">{col}</g>')
            out.append(text(cx, base - total * scale - 7, str(total), 14, t["ink"], cls="sans num",
                            weight=600, delay=d + 0.55))
        out.append(text(cx, base + 22, f"{year % 100:02d}", 14, t["muted"] if total else t["rule"], cls="sans num"))
    span = f"{years[0]}–{years[-1]}"
    out.append(text(0, base + 50, f"年份 {span}・{years[-1]} 年進行中" if zh else f"Years {span}; {years[-1]} so far",
                    14, t["muted"], anchor="start"))
    return svg(NW, base + 60, "\n".join(out), title, lang=lang)


# ---------------------------------------------------------------- 9. language switch

def lang_switch(t, lang):
    """A two-part toggle; the current language is filled. The whole image links to the other page."""
    W, H, half = 172, 34, 86
    on = 0 if lang == "zh" else half
    out = [
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="{H / 2 - 0.5}" fill="none" '
        f'stroke="{t["rule"]}"/>',
        f'<rect x="{on + 3}" y="3" width="{half - 6}" height="{H - 6}" rx="{H / 2 - 3}" fill="{t["ink"]}" '
        f'fill-opacity=".09"/>',
        text(half / 2, 22, "中文", 13, t["ink"] if lang == "zh" else t["muted"], weight=600 if lang == "zh" else None),
        text(half + half / 2, 22, "English", 13, t["ink"] if lang == "en" else t["muted"],
             weight=600 if lang == "en" else None),
    ]
    title = "語言：中文（目前）、English" if lang == "zh" else "Language: 中文, English (current)"
    return svg(W, H, "\n".join(out), title, lang=lang)


# ---------------------------------------------------------------- README data sections

START, END = "<!-- stats:start -->", "<!-- stats:end -->"


def svg_name(name, lang, theme):
    return f"{name}{'-en' if lang == 'en' else ''}-{theme}.svg"


def narrow_name(name, lang):
    return f"{name}{'-en' if lang == 'en' else ''}-narrow.svg"


def picture(name, alt, lang):
    return (f'<picture>\n'
            f'  <source media="{NARROW_MEDIA}" srcset="{RAW}/svg/{narrow_name(name, lang)}">\n'
            f'  <source media="(prefers-color-scheme: dark)" srcset="{RAW}/svg/{svg_name(name, lang, "dark")}">\n'
            f'  <source media="(prefers-color-scheme: light)" srcset="{RAW}/svg/{svg_name(name, lang, "light")}">\n'
            f'  <img alt="{alt}" src="{RAW}/svg/{svg_name(name, lang, "light")}" width="100%">\n'
            f'</picture>')


def readme_block(stats, alts, lang, today):
    zh = lang == "zh"
    docs, laws = stats["documents"], stats["legislation"]
    when = date_text(stats["fetched"], lang)
    if zh:
        lines = ["## 數據", "",
                 f"以下統計自[法律公文系統](https://law.cksc.tw)的公開資料，至 {when}；保密或未發布的公文不計入。", ""]
        heads = ["每期間的公文", "法令體系", "每年制定的法令", "條文最多的法令"]
    else:
        lines = ["## Data", "",
                 f"Figures come from the public records of the [Law and Documents System](https://law.cksc.tw), "
                 f"as of {when}. Confidential and unpublished documents are not counted. English titles of "
                 "laws are informal translations.", ""]
        heads = ["Public documents per period", "Legislation by category", "Legislation enacted per year",
                 "Longest legislation"]
    for head, name in zip(heads, ("docs", "laws", "enacted", "articles")):
        lines += [f"### {head}", "", picture(name, alts[name], lang), ""]
    b = {k: branch_name(k, lang) for k in BRANCH}
    lines += ["<details>", f"<summary>{'數據表' if zh else 'Data tables'}</summary>", "<br>", "", heads[0], "",
              f"| {'期間' if zh else 'Period'} | {b['exec']} | {b['asm']} | {b['jud']} | "
              f"{'其他' if zh else 'Other'} | {'合計' if zh else 'Total'} |",
              "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for r in docs:
        note = ("（進行中）" if zh else " (in progress)") if r["reign"] == stats["current"] else ""
        lines.append(f"| {r['reign']}{note}<br><sub>{reign_months(r['reign'], lang)}</sub> | {r['exec']} | "
                     f"{r['asm']} | {r['jud']} | {r['other']} | {r['total']} |")
    by_cat = category_counts(laws)
    lines += ["", heads[1], "",
              "| 類別 | 現行 | 凍結或失效 | 合計 |" if zh else "| Category | In force | Frozen or void | Total |",
              "| --- | ---: | ---: | ---: |"]
    for _, cats in LAW_GROUPS:
        for c in cats:
            cur, off = by_cat.get(c, (0, 0))
            lines.append(f"| {category_name(c, lang)} | {cur} | {off} | {cur + off} |")
    lines += ["", heads[2], "", "| 年 | 部數 | 法令 |" if zh else "| Year | Count | Legislation |",
              "| --- | ---: | --- |"]
    for year in sorted({l["enacted"][:4] for l in laws}):
        group = [l for l in laws if l["enacted"][:4] == year]
        sep = "、" if zh else ", "
        names = sep.join(f"[{law_title(l, lang)}]({l['url']})" for l in group)
        lines.append(f"| {year} | {len(group)} | {names} |")
    lines += ["", heads[3], "", "| 法令 | 條數 | 狀態 |" if zh else "| Legislation | Articles | Status |",
              "| --- | ---: | --- |"]
    for l in longest(laws):
        status = l["status"] if zh else STATUS_EN.get(l["status"], l["status"])
        lines.append(f"| [{law_title(l, lang)}]({l['url']}) | {l['articles']} | {status} |")
    lines += ["", "</details>", "", "<br>"]
    return "\n".join(lines)


def write_readme(path, block):
    if not path.exists():
        print(f"  skipped {path.relative_to(ROOT)}: not found")
        return
    text_ = path.read_text(encoding="utf-8")
    if START not in text_ or END not in text_:
        sys.exit(f"{path.relative_to(ROOT)} has no {START} … {END} markers; add them where the data goes.")
    head, rest = text_.split(START, 1)
    _, tail = rest.split(END, 1)
    path.write_text(f"{head}{START}\n{block}\n{END}{tail}", encoding="utf-8")


def alt_of(svg_text):
    return re.search(r"<title>(.*?)</title>", svg_text, re.S).group(1)


# ---------------------------------------------------------------- contrast report

def luminance(hex_):
    rgb = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true", help="reuse images/data/law-stats.json")
    args = ap.parse_args()
    today = dt.date.today()
    if args.offline:
        stats = json.loads(DATA.read_text(encoding="utf-8"))
    else:
        print(f"fetching stats from {LAW_MCP}")
        try:
            stats = fetch_stats(today)
            DATA.parent.mkdir(parents=True, exist_ok=True)
            DATA.write_text(json.dumps(stats, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        except Exception as e:  # keep building from the last good fetch
            if not DATA.exists():
                raise
            print(f"  fetch failed ({e}); using {DATA.relative_to(ROOT)}")
            stats = json.loads(DATA.read_text(encoding="utf-8"))
    term = current_reign(today)[0]

    ICONS.mkdir(parents=True, exist_ok=True)
    SVGS.mkdir(parents=True, exist_ok=True)
    icons = {key: base64.b64encode(build_icon(key).read_bytes()).decode() for key in LOGOS}
    makers = {
        "hero": lambda t, lang: hero(t, term, lang),
        "branches": lambda t, lang: branches(t, icons, lang),
        "executive": executive,
        "timeline": lambda t, lang: timeline(t, today, term, lang),
        "docs": lambda t, lang: docs_chart(t, stats, lang),
        "laws": lambda t, lang: laws_chart(t, stats, lang),
        "enacted": lambda t, lang: enacted_chart(t, stats, today, lang),
        "articles": lambda t, lang: articles_chart(t, stats, lang),
        "lang": lang_switch,
    }
    narrow = {
        "hero": lambda t, lang, title: hero_narrow(t, term, lang, title),
        "branches": lambda t, lang, title: branches_narrow(t, icons, lang, title),
        "executive": executive_narrow,
        "timeline": lambda t, lang, title: timeline_narrow(t, today, term, lang, title),
        "docs": lambda t, lang, title: docs_narrow(t, stats, lang, title),
        "laws": lambda t, lang, title: laws_narrow(t, stats, lang, title),
        "enacted": lambda t, lang, title: enacted_narrow(t, stats, today, lang, title),
        "articles": lambda t, lang, title: articles_narrow(t, stats, lang, title),
    }
    count = 0
    for lang in ("zh", "en"):
        alts = {}
        for theme, t in THEMES.items():
            for name, make in makers.items():
                out = make(t, lang)
                (SVGS / svg_name(name, lang, theme)).write_text(out, encoding="utf-8")
                alts[name] = alt_of(out)
                count += 1
        for name, make in narrow.items():  # phone layouts, one file for both themes
            out = self_themed(make(THEMES["light"], lang, alts[name]))
            (SVGS / narrow_name(name, lang)).write_text(out, encoding="utf-8")
            count += 1
        write_readme(READMES[lang], readme_block(stats, alts, lang, today))
    for theme, t in THEMES.items():
        print(f"{theme}: " + ", ".join(f"{k} {contrast(v, t['bg']):.1f}:1"
                                       for k, v in t.items() if k not in ("bg", "rule")))
    print(f"wrote {count} svgs and the data sections of the READMEs")


if __name__ == "__main__":
    main()
