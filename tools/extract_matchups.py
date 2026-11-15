"""Read the Force Disposition / Mission matchup header off each layout page.

Each layout page carries two boxed cards at the top (left and right of a 'VS'), each
holding a FORCE DISPOSITION value and a MISSION value, plus a 'LAYOUT x' title below.
Spans are bucketed by card (x) and by section (y, split at the card's divider line).

  python tools/extract_matchups.py "warhammer_40,000_event_companion.pdf" 9 53
"""

import csv
import json
import sys
from pathlib import Path

import pymupdf

LABELS = {"FORCE DISPOSITION", "MISSION"}
HEADER_BOTTOM = 220  # cards live above this; 'LAYOUT x' sits below it
SECTION_SPLIT = 164  # divider line inside each card
COLUMN_SPLIT = 297  # 'VS' sits on this line, between the two cards


def header_spans(page):
    for block in page.get_text("dict")["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            for span in line["spans"]:
                text = " ".join(span["text"].split())
                if text:
                    yield text, span["bbox"]


def parse_page(page):
    cards = {"left": {"force_disposition": [], "mission": []},
             "right": {"force_disposition": [], "mission": []}}
    layout = None

    for text, (x0, y0, x1, y1) in header_spans(page):
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if text.upper().startswith("LAYOUT ") and 220 < cy < 260:
            layout = text.split(None, 1)[1].strip()
            continue
        if cy > HEADER_BOTTOM or text.upper() in LABELS or text.upper() == "VS":
            continue
        side = "left" if cx < COLUMN_SPLIT else "right"
        section = "force_disposition" if cy < SECTION_SPLIT else "mission"
        cards[side][section].append(text)

    for side in cards:
        for key in cards[side]:
            words = " ".join(cards[side][key]).split()
            # not str.title(): it would turn "DESTROYER'S" into "Destroyer'S"
            cards[side][key] = " ".join(w[:1].upper() + w[1:].lower() for w in words)

    return layout, cards


def main():
    pdf, first, last = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    doc = pymupdf.open(pdf)
    rows = []
    for n, pno in enumerate(range(first, last + 1), start=1):
        layout, cards = parse_page(doc[pno - 1])
        rows.append({
            "map": f"map_{n:02d}.png",
            "page": pno,
            "layout": layout,
            "left_force_disposition": cards["left"]["force_disposition"],
            "left_mission": cards["left"]["mission"],
            "right_force_disposition": cards["right"]["force_disposition"],
            "right_mission": cards["right"]["mission"],
        })

    out = Path(sys.argv[4]) if len(sys.argv) > 4 else Path(".")
    out.mkdir(parents=True, exist_ok=True)
    with (out / "matchups.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (out / "matchups.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")

    for r in rows:
        print(f"{r['map']} p{r['page']} [{r['layout']}]  "
              f"{r['left_force_disposition']} / {r['left_mission']}  VS  "
              f"{r['right_force_disposition']} / {r['right_mission']}")


if __name__ == "__main__":
    main()
