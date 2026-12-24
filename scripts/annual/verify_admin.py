"""管理后台验收：上传→进度→切片→删除级联 的浏览器截图与 API 链路验证。
运行：venv-test python scripts/annual/verify_admin.py <base_url> <admin_password>"""
import io
import json
import sys
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:3100"
# 登录与管理端点直连 api（proxy 白名单不含 login；管理权限由 api 复核）。
API = sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:8000"
PW = sys.argv[2]

MIN_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj
trailer<</Root 1 0 R>>
%%EOF"""

# —— API 链路：登录 → 上传 → 进度出现待提交 → 删除级联 ——
login_data = json.dumps({"password": PW}).encode()
req = urllib.request.Request(API + "/session", data=login_data,
                             headers={"Content-Type": "application/json",
                                      "Origin": BASE})
cookie = ""
with urllib.request.urlopen(req, timeout=15) as r:
    cookie = "; ".join(f"{c.name}={c.value}" for c in
                       [type("C", (), {"name": "esg_session"})] and [])
    cookie = r.headers.get("set-cookie", "").split(";")[0]
print("login ok, cookie:", cookie[:20] + "...")

import os
import uuid
# 清理上轮残留（幂等）
try:
    import subprocess as _sp
    _pw = os.environ.get("ADMIN_PASSWORD", "")
    _req = urllib.request.Request(API + "/session", method="POST",
        data=json.dumps({"password": _pw}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(_req, timeout=15) as _r:
        _tok = _r.headers.get("set-cookie", "").split(";")[0]
    _req = urllib.request.Request(API + "/admin/reports/9999992026", method="DELETE",
        data=json.dumps({"confirm": "验收测试公司"}).encode(),
        headers={"Content-Type": "application/json", "Cookie": _tok})
    try:
        with urllib.request.urlopen(_req, timeout=15) as _r:
            print("cleanup:", json.loads(_r.read()))
    except urllib.error.HTTPError as _e:
        print("cleanup skip:", _e.code)
except Exception as _e:
    print("cleanup err:", _e)

boundary = uuid.uuid4().hex
parts = []
for name, value in (("code", "999999"), ("name", "验收测试公司"), ("year", "2026"),
                    ("title", "验收测试公司 2026 年度报告")):
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"test.pdf\"\r\nContent-Type: application/pdf\r\n\r\n".encode()
             + MIN_PDF + b"\r\n")
parts.append(f"--{boundary}--\r\n".encode())
body = b"".join(parts)
req = urllib.request.Request(API + "/admin/reports", data=body, method="POST",
                             headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                      "Cookie": cookie})
with urllib.request.urlopen(req, timeout=30) as r:
    result = json.loads(r.read())
print("upload:", result)

req = urllib.request.Request(API + "/admin/ingest-status", headers={"Cookie": cookie})
try:
    with urllib.request.urlopen(req, timeout=15) as r:
        status = json.loads(r.read())
    row = next(x for x in status["reports"] if x["rid"] == "9999992026")
    print("progress row:", row["status"], "| progress:", row["progress"])
except urllib.error.HTTPError as e:
    # 本地未跑常驻管线时无快照，属预期（api 设计内 503）
    print("progress:", e.code, json.loads(e.read()).get("detail", "")[:40])

# —— 浏览器截图：进度面板 / 切片汇总+表 / 全文展开 ——
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(BASE + "/admin/login")
    page.fill("input[type=password]", PW)
    page.click("button[type=submit]")
    page.wait_for_url("**/admin", timeout=30000)
    page.wait_for_timeout(1200)
    page.click("text=解析进度")
    page.wait_for_timeout(1500)
    page.screenshot(path="docs/ingest-progress.png", full_page=True)
    print("shot: docs/ingest-progress.png")
    page.click("text=报告管理")
    page.wait_for_timeout(800)
    page.click("text=切片")
    page.wait_for_timeout(1500)
    page.screenshot(path="docs/chunks-dialog.png", full_page=True)
    print("shot: docs/chunks-dialog.png")
    page.click(".chunk-row >> nth=0")
    page.wait_for_timeout(800)
    page.screenshot(path="docs/chunks-full.png", full_page=True)
    print("shot: docs/chunks-full.png")
    browser.close()

# —— 删除级联 ——
req = urllib.request.Request(API + "/admin/reports/9999992026", method="DELETE",
                             data=json.dumps({"confirm": "验收测试公司"}).encode(),
                             headers={"Cookie": cookie, "Content-Type": "application/json"})
req.data = json.dumps({"confirm": "验收测试公司"}).encode()
with urllib.request.urlopen(req, timeout=15) as r:
    print("delete:", json.loads(r.read()))
req = urllib.request.Request(BASE + "/api/admin/ingest-status", headers={"Cookie": cookie})
with urllib.request.urlopen(req, timeout=15) as r:
    status = json.loads(r.read())
print("still-listed:", any(x["rid"] == "9999992026" for x in status["reports"]))
