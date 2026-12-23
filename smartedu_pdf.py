# -*- coding: utf-8 -*-
"""按 contentId 从国家中小学智慧教育平台下载教材 PDF。

前置：浏览器登录 basic.smartedu.cn 后，页面 localStorage 里的
ND_UC_AUTH-...-token 含 access_token；本脚本从 ~/Downloads/nd_auth.json 读取。

用法：python smartedu_pdf.py <contentId> [--out 目录]
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

TOKEN_FILE = Path.home() / "Downloads" / "nd_auth.json"
DEFAULT_OUT = Path(__file__).resolve().parent / "pdf_output" / "教材"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
DETAIL = ("https://s-file-1.ykt.cbern.com.cn/zxx/ndrv2/resources/"
          "tch_material/details/{cid}.json")


def load_token():
    if not TOKEN_FILE.exists():
        sys.exit(f"缺少令牌文件: {TOKEN_FILE}\n请先在浏览器登录平台，再导出 nd_auth.json")
    return json.loads(TOKEN_FILE.read_text(encoding="utf-8"))["access_token"]


def find_pdf(detail):
    items = detail.get("ti_items") or []
    for it in items:
        if it.get("ti_format") == "pdf":
            for u in it.get("ti_storages") or []:
                if str(u).lower().endswith(".pdf"):
                    return u
    for u in re.findall(r"https?://[^\"\s]+?\.pdf", json.dumps(detail)):
        return u
    return None


def safe_title(detail):
    t = (detail.get("global_title") or {}).get("zh-CN") or detail.get("id")
    t = t.replace("（根据2022年版课程标准修订）", "")
    return re.sub(r'[\\/:*?"<>|]', "_", t).strip()


def download(url, path, token):
    headers = {"User-Agent": UA, "Referer": "https://basic.smartedu.cn/",
               "Origin": "https://basic.smartedu.cn", "X-ND-AUTH": token}
    with requests.get(url, headers=headers, timeout=(30, 300), stream=True) as r:
        if r.status_code != 200:
            sys.exit(f"下载被拒绝: HTTP {r.status_code}")
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        t0 = time.time()
        tmp = path.with_suffix(".part")
        with open(tmp, "wb") as fh:
            for chunk in r.iter_content(1024 * 512):
                fh.write(chunk)
                got += len(chunk)
                if total and got % (20 * 1024 * 1024) < 512 * 1024:
                    pct = got * 100 / total
                    print(f"  {got/1048576:6.1f} / {total/1048576:.1f} MB  {pct:5.1f}%",
                          flush=True)
        tmp.replace(path)
    cost = time.time() - t0
    print(f"[完成] {got/1048576:.1f} MB  {cost:.0f}s  -> {path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("content_id")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    outdir = Path(args.out) if args.out else DEFAULT_OUT
    outdir.mkdir(parents=True, exist_ok=True)

    token = load_token()
    detail = requests.get(DETAIL.format(cid=args.content_id),
                          headers={"User-Agent": UA,
                                   "Referer": "https://basic.smartedu.cn/"},
                          timeout=40).json()
    title = safe_title(detail)
    url = find_pdf(detail)
    if not url:
        sys.exit("详情里没找到 PDF 资源")
    print(f"教材: {title}")
    print(f"地址: {urlparse(url).netloc}{urlparse(url).path[-40:]}")
    download(url, outdir / f"{title}.pdf", token)


if __name__ == "__main__":
    main()
