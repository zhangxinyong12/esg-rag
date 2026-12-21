"""按已审定清单补齐公开原件，只写缺失文件，不修改采集登记表。"""
import argparse
import re
import time
from uuid import uuid4

import requests

from .artifacts import checksum
from .corpus import DATA, ROOT, reports


def fetch(row, client):
    rid = row["announcement_id"]
    url = row["url"]
    if not re.fullmatch(r"https?://static\.cninfo\.com\.cn/finalpage/\d{4}-\d\d-\d\d/"
                        + re.escape(rid) + r"\.[pP][dD][fF]", url):
        raise ValueError("请核实巨潮来源 " + rid)
    path = (ROOT / row["path"]).resolve()
    if not path.is_relative_to((DATA / "raw").resolve()) or path.suffix.lower() != ".pdf":
        raise ValueError("无效原件目录")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix("." + uuid4().hex + ".part")
        try:
            time.sleep(1)
            with client.get(url.replace("http://", "https://"), stream=True, allow_redirects=False,
                            timeout=(12, 120)) as response, temp.open("xb") as output:
                if response.status_code != 200:
                    raise ValueError(f"{rid} 下载 HTTP {response.status_code}")
                for chunk in response.iter_content(262144):
                    output.write(chunk)
                    if output.tell() > 200_000_000:
                        raise ValueError("文件过大 " + rid)
            if checksum(temp) != row["sha256"]:
                raise ValueError("来源内容已变更 " + rid)
            # 独占创建，避免两个任务同时运行时覆盖原件。
            path.hardlink_to(temp)
        finally:
            temp.unlink(missing_ok=True)
    if checksum(path) != row["sha256"]:
        raise ValueError("已有文件与清单不一致，已保留原件 " + rid)
    print(rid, "已核对")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--code")
    cli.add_argument("--year", type=int)
    args = cli.parse_args()
    selected = [r for r in reports() if (not args.code or r["code"] == args.code)
                and (not args.year or int(r["year"]) == args.year)]
    if not selected:
        cli.error("清单未命中")
    with requests.Session() as session:
        session.trust_env = False
        for row in selected:
            fetch(row, session)
