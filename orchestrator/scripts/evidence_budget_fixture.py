"""A synthetic two-column budget page, shared by the evidence-table tests.

The text is laid out the way a PDF text layer extracts a Low/High budget page: header lines, area lines that
carry a single number each, the "Low" and "High" column headers on their own lines, section headers with no
numbers, row labels followed by their Low and High figures on separate lines, a final row whose label carries
its Low figure inline, and an "Estimated Total:" line whose two figures sit on the next line with no label.

Every figure is made up. The High column is the one a ranking question is about; its order differs from the
Low column's and from document order, and its largest value is the LAST row on the page.

    row (document order)            Low        High
    Distributed Audio            84,300     198,750
    Media Lounge                 26,900      58,200
    Display and Projection      101,200     142,600
    Automated Shades             54,800     126,300
    Lighting Control             92,400     206,800
    Network and Wi-Fi            17,600      39,850
    Power Conditioning            9,250      21,400
    Acoustic Treatment & Millwork 98,700     231,450
    Estimated Total             485,150   1,025,350
"""
from __future__ import annotations

SOURCE_FILENAME = "Kestrelmoor budget.pdf"
PAGE = 3

PAGE_TEXT = """KESTRELMOOR
Technology Allowance Summary - preliminary, for pricing discussion only

Conditioned Area: 9,640
-Guest Wing: 1,215

Low
High
Audio and Video:
Allowances cover equipment, rough-in wiring, trim-out, programming and commissioning labor.

    Distributed Audio Budget
84,300
198,750
    Media Lounge Budget
26,900
58,200
    Display and Projection Budget
101,200
142,600

Lighting and Shading:
Fixture and shade fabric selections are by others; control processors, motors, keypads and sensors are included.

    Automated Shades Budget
54,800
126,300
    Lighting Control Budget
92,400
206,800

Network and Power:
Includes enterprise access points, managed switching, the equipment rack, surge protection and battery backup.

    Network and Wi-Fi Budget
17,600
39,850
    Power Conditioning Budget
9,250
21,400

Acoustic Treatment & Millwork 98,700
231,450
Estimated Total:
$485,150 $1,025,350
"""

# Figures as they appear on the page, in document order.
LOW = ["84,300", "26,900", "101,200", "54,800", "92,400", "17,600", "9,250", "98,700"]
HIGH = ["198,750", "58,200", "142,600", "126,300", "206,800", "39,850", "21,400", "231,450"]
LOW_TOTAL = "485,150"
HIGH_TOTAL = "1,025,350"


def payload() -> dict:
    """The stored chunk payload for this page, as an uploaded (session-scoped) document."""
    return {"text": PAGE_TEXT, "source_scope": "session", "source_filename": SOURCE_FILENAME,
            "source_page": PAGE, "chunk_index": 0, "source": SOURCE_FILENAME}
