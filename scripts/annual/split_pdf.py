"""把年报 PDF 切分为 ≤200 页的部分（pypdfium2 import_pages）。"""
import sys
from pathlib import Path

import pypdfium2 as pdfium

for year, total in ((2024, 301), (2025, 305)):
    src_path = Path(f"D:/esg-rag/data/raw/annual/600233-{year}-annual.pdf")
    src = pdfium.PdfDocument(src_path)
    n = len(src)
    limit = 200
    part = 0
    start = 0
    while start < n:
        end = min(start + limit, n)
        part += 1
        dest_path = Path(f"D:/esg-rag/data/raw/annual/600233-{year}-annual-p{part}.pdf")
        dest = pdfium.PdfDocument.new()
        dest.import_pages(src, pages=range(start, end), index=len(dest))
        dest.save(dest_path)
        size = len(dest_path.read_bytes())
        print(f"p{part}: pages {start+1}-{end} -> {dest_path.name} ({size//1024}KB)")
        start = end
    src.close()
print("SPLIT-OK")
