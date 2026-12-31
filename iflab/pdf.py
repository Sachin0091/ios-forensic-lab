"""A tiny dependency-free PDF writer (text, headings, tables, page breaks) used for the PDF case report.
Uses the 14 standard PDF fonts, so text outside Latin-1 (e.g. Devanagari names) is shown as '?'.
The HTML report keeps every character; print it to PDF from the browser for full Unicode."""
import time
import zlib

W, H, M = 595, 842, 42          # A4 portrait, points
FONTS = {"R": "Helvetica", "B": "Helvetica-Bold", "M": "Courier"}
WIDTH = {"R": 0.5, "B": 0.55, "M": 0.6}     # average glyph width factor (good enough for wrapping)


def _esc(s: str) -> str:
    s = str(s).encode("cp1252", "replace").decode("latin-1")   # WinAnsi = cp1252: keeps ’ “ ” – € etc.
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").replace("\r", "")


class PDF:
    def __init__(self, title: str):
        self.title = title
        self.pages: list[list[str]] = []
        self.y = 0
        self._new()

    def _new(self):
        self.pages.append([])
        self.y = H - M

    def _need(self, h):
        if self.y - h < M + 14:
            self._new()

    def _text(self, x, y, s, font="R", size=10, color=(0, 0, 0)):
        r, g, b = color
        self.pages[-1].append(f"BT {r} {g} {b} rg /{font} {size} Tf {x:.1f} {y:.1f} Td ({_esc(s)}) Tj ET")

    def wrap(self, s: str, font: str, size: float, width: float) -> list[str]:
        maxc = max(8, int(width / (size * WIDTH[font])))
        out = []
        for para in str(s).split("\n"):
            line = ""
            for word in para.split(" "):
                while len(word) > maxc:
                    if line:
                        out.append(line)
                        line = ""
                    out.append(word[:maxc])
                    word = word[maxc:]
                cand = (line + " " + word).strip() if line else word
                if len(cand) > maxc:
                    out.append(line)
                    line = word
                else:
                    line = cand
            out.append(line)
        return out

    def h1(self, s):
        self._need(40)
        self.y -= 26
        self._text(M, self.y, s, "B", 18)
        self.y -= 8

    def h2(self, s):
        self._need(36)
        self.y -= 22
        self._text(M, self.y, s, "B", 13, (0.1, 0.25, 0.55))
        self.pages[-1].append(f"0.8 0.83 0.88 RG 0.6 w {M} {self.y - 4:.1f} m {W - M} {self.y - 4:.1f} l S")
        self.y -= 10

    def para(self, s, font="R", size=9.5, color=(0, 0, 0)):
        for line in self.wrap(s, font, size, W - 2 * M):
            self._need(size + 3)
            self.y -= size + 3
            self._text(M, self.y, line, font, size, color)
        self.y -= 3

    def kv(self, rows):
        for k, v in rows:
            lines = self.wrap(v, "R", 9.5, W - 2 * M - 150)
            self._need(12 * len(lines))
            self.y -= 12
            self._text(M, self.y, k, "B", 9.5)
            for i, line in enumerate(lines):
                if i:
                    self.y -= 12
                self._text(M + 150, self.y, line, "R", 9.5)
        self.y -= 4

    def table(self, head, rows, widths=None, size=8.5):
        n = len(head)
        widths = widths or [1] * n
        tot = sum(widths)
        cw = [(W - 2 * M) * w / tot for w in widths]

        def row(cells, font, shade):
            wrapped = []
            for i, c in enumerate(cells):
                lines = self.wrap("" if c is None else c, font, size, cw[i] - 6)
                if len(lines) > 6:                       # long cells are cut: say so instead of dropping silently
                    lines = lines[:5] + [lines[5][:max(len(lines[5]) - 3, 0)] + "..."]
                wrapped.append(lines)
            h = max(len(w) for w in wrapped) * (size + 2.5) + 4
            if self.y - h < M + 14:
                self._new()
                row(head, "B", True)
            if shade:
                self.pages[-1].append(f"0.93 0.95 0.98 rg {M} {self.y - h:.1f} {W - 2 * M} {h:.1f} re f")
            x = M
            for i, lines in enumerate(wrapped):
                for j, line in enumerate(lines):
                    self._text(x + 3, self.y - (j + 1) * (size + 2.5), line, font, size)
                x += cw[i]
            self.y -= h
        row(head, "B", True)
        for r in rows:
            row([str(c) if c is not None else "" for c in r], "R", False)
        self.y -= 6

    def output(self) -> bytes:
        objs = []

        def add(b: bytes) -> int:
            objs.append(b)
            return len(objs)
        font_ids = {k: add(f"<< /Type /Font /Subtype /Type1 /BaseFont /{v} /Encoding /WinAnsiEncoding >>".encode())
                    for k, v in FONTS.items()}
        pages_id = add(b"")  # placeholder
        kids = []
        total = len(self.pages)
        for i, ops in enumerate(self.pages):
            foot = (f"BT 0.45 0.45 0.45 rg /R 8 Tf {M} 22 Td ({_esc(self.title)}) Tj ET "
                    f"BT 0.45 0.45 0.45 rg /R 8 Tf {W - M - 60} 22 Td (Page {i + 1} of {total}) Tj ET")
            stream = zlib.compress(("\n".join(ops) + "\n" + foot).encode("latin-1", "replace"))
            cid = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream")
            fonts = " ".join(f"/{k} {v} 0 R" for k, v in font_ids.items())
            kids.append(add(f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 {W} {H}] "
                            f"/Resources << /Font << {fonts} >> >> /Contents {cid} 0 R >>".encode()))
        objs[pages_id - 1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
        info = add(f"<< /Title ({_esc(self.title)}) /Producer (iOS Forensic Lab) "
                   f"/CreationDate (D:{time.strftime('%Y%m%d%H%M%S')}) >>".encode("latin-1", "replace"))
        cat = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode())
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offs = []
        for i, o in enumerate(objs, 1):
            offs.append(len(out))
            out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
        out += "".join(f"{o:010d} 00000 n \n" for o in offs).encode()
        out += f"trailer\n<< /Size {len(objs) + 1} /Root {cat} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return bytes(out)
