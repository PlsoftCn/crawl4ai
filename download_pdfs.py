# -*- coding: utf-8 -*-
"""从网页中找出 PDF 链接并批量下载到本地。

用法：
    python download_pdfs.py <网页或PDF地址> [--out 目录] [--pdf-only]

- 传入网页：抓取页面（含 JS 渲染），提取所有 .pdf 链接与 /pdf/ 形式的链接后下载
- 传入 PDF 直链：直接下载该文件
- 只下载真正是 PDF 的内容（校验文件头 %PDF），避免下到登录页
"""
import argparse
import asyncio
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import requests

BASE = Path(__file__).resolve().parent
DEFAULT_OUT = BASE / "pdf_output"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

PDF_EXT = re.compile(r"\.pdf($|[?#])", re.I)
PDF_PATH = re.compile(r"/pdf/[\w.\-]+", re.I)


def looks_pdf(url):
    return bool(PDF_EXT.search(url) or PDF_PATH.search(url))


def filename_for(url):
    path = unquote(urlparse(url).path)
    name = os.path.basename(path.rstrip("/")) or "file"
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def guess_name_from_headers(resp):
    cd = resp.headers.get("Content-Disposition", "")
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.I)
    if m:
        return re.sub(r'[\\/:*?"<>|]', "_", unquote(m.group(1).strip()))
    return None


def collect_links_from_html(html, base_url):
    hrefs = re.findall(r'href\s*=\s*["\']([^"\']+)["\']', html, re.I)
    return {urljoin(base_url, unquote(h)) for h in hrefs}


async def collect_links_by_crawler(url):
    """用 crawl4ai 抓一遍，拿到 JS 渲染后的链接（失败返回空集）。"""
    try:
        from crawl4ai import AsyncWebCrawler
        async with AsyncWebCrawler(verbose=False) as crawler:
            res = await crawler.arun(url=url)
        if not res.success:
            return set()
        found = set()
        links = res.links or {}
        for group in links.values():
            if isinstance(group, list):
                for item in group:
                    href = item.get("href") if isinstance(item, dict) else item
                    if href:
                        found.add(href)
        if res.markdown:
            found |= {urljoin(url, m) for m in
                      re.findall(r"\]\((https?://[^)\s]+)\)", str(res.markdown))}
        return found
    except Exception as exc:
        print(f"[提示] 浏览器抓取未成功（{exc.__class__.__name__}），改用静态 HTML 解析")
        return set()


def fetch(url, session):
    """取响应：先按浏览器身份，403 或超时则降级重试，最多 3 次。"""
    last = None
    for attempt in range(3):
        headers = None if attempt == 0 else {"User-Agent": "curl/8.4.0"}
        try:
            if headers is None:
                resp = session.get(url, timeout=120, stream=True, allow_redirects=True)
            else:
                resp = requests.get(url, timeout=120, stream=True,
                                    allow_redirects=True, headers=headers)
        except Exception as exc:
            last = exc
            print(f"  [重试 {attempt + 1}/3] {exc.__class__.__name__}")
            continue
        if resp.status_code == 403:
            resp.close()
            continue
        return resp
    if last:
        raise last
    raise RuntimeError("请求被拒绝（403）")


def download(url, outdir, session):
    try:
        resp = fetch(url, session)
    except Exception as exc:
        print(f"  [失败] {url} -> {exc.__class__.__name__}")
        return None
    with resp:
        if resp.status_code != 200:
            print(f"  [跳过] HTTP {resp.status_code}  {url}")
            return None
        chunk = next(resp.iter_content(8192), b"")
        if not chunk.startswith(b"%PDF"):
            print(f"  [跳过] 不是 PDF 内容（可能是登录页/跳转页）  {url}")
            return None
        name = guess_name_from_headers(resp) or filename_for(resp.url or url)
        path = outdir / name
        idx = 1
        while path.exists():
            path = outdir / f"{path.stem}_{idx}.pdf"
            idx += 1
        size = 0
        try:
            with open(path, "wb") as fh:
                fh.write(chunk)
                size += len(chunk)
                for more in resp.iter_content(65536):
                    fh.write(more)
                    size += len(more)
        except Exception as exc:
            if path.exists():
                path.unlink(missing_ok=True)
            print(f"  [失败] 传输中断（{exc.__class__.__name__}）  {url}")
            return None
    print(f"  [完成] {size / 1024:.0f} KB  -> {path.name}")
    return path


NEXT_TEXT = ("下一页", "下页", "下一頁", "后一页", "next page", "next")
NEXT_SYMBOL = {"›", "»", ">", "»", "→"}
PREV_TEXT = ("上一页", "上页", "上一頁", "前一页", "prev", "previous")
PREV_SYMBOL = {"‹", "«", "<", "←"}


def decode_html(resp):
    """按响应头/内容判断编码，避免中文页面被按 latin-1 解成乱码。"""
    raw = resp.content
    ctype = resp.headers.get("Content-Type", "")
    m = re.search(r"charset=([\w\-]+)", ctype, re.I)
    if m:
        try:
            return raw.decode(m.group(1), errors="replace")
        except LookupError:
            pass
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_page(html, page_url):
    """返回 (本页 pdf 链接集合, 下一页链接或 None)。"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    pdfs = set()
    next_url = None
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("javascript:", "#", "mailto:")):
            continue
        full = urljoin(page_url, unquote(href))
        if "pdf" in full.lower() and looks_pdf(full):
            pdfs.add(full)
        t = a.get_text(strip=True).lower()
        rel = " ".join(a.get("rel", [])).lower()
        if next_url is not None:
            continue
        if "next" in rel:
            next_url = full
        elif t in NEXT_SYMBOL or (t and len(t) <= 10 and any(w in t for w in NEXT_TEXT)):
            if not (t in PREV_SYMBOL or any(w in t for w in PREV_TEXT)):
                next_url = full
    return pdfs, next_url


def iter_pages(start, max_pages):
    """按“下一页”逐页前进，产出 (页码, 页面地址, html)。"""
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    seen = set()
    url, idx = start, 1
    while url and idx <= max_pages and url not in seen:
        seen.add(url)
        try:
            resp = fetch(url, session)
            html = decode_html(resp)
            resp.close()
        except Exception as exc:
            print(f"  [第{idx}页失败] {exc.__class__.__name__}  {url}")
            return
        yield idx, url, html
        if idx == max_pages:
            return
        try:
            _, nxt = parse_page(html, url)
        except Exception:
            nxt = None
        if not nxt or nxt in seen:
            return
        url = nxt
        idx += 1


def collect_pdf_links_paged(start, max_pages):
    found, order = set(), []
    for idx, page_url, html in iter_pages(start, max_pages):
        pdfs, _ = parse_page(html, page_url)
        if not pdfs:
            # 可能是 JS 渲染的列表，退回浏览器抓取
            rendered = asyncio.run(collect_links_by_crawler(page_url))
            pdfs = {l for l in rendered if looks_pdf(l)}
        new = [p for p in pdfs if p not in found]
        found.update(new)
        order.extend(new)
        print(f"  [第{idx}页] {page_url}  ->  {len(new)} 个 PDF")
    return order


def run(target, outdir=None, only_pdf=True, pages=1):
    outdir = Path(outdir) if outdir else DEFAULT_OUT
    outdir.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update({
        "User-Agent": UA,
        "Accept": "application/pdf,text/html;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": target,
    })

    if looks_pdf(target):
        print(f"直链下载: {target}")
        return [download(target, outdir, session)]

    if pages > 1:
        print(f"分页抓取: {target}  最多 {pages} 页")
        pdfs = collect_pdf_links_paged(target, pages)
    else:
        print(f"抓取页面: {target}")
        candidates = asyncio.run(collect_links_by_crawler(target))
        if not candidates:
            try:
                html = session.get(target, timeout=45).text
                candidates = collect_links_from_html(html, target)
            except Exception as exc:
                print(f"[错误] 页面获取失败: {exc}")
                return []
        pdfs, seen = [], set()
        for link in candidates:
            if "pdf" not in link.lower():
                continue
            if only_pdf and not looks_pdf(link):
                continue
            if link in seen:
                continue
            seen.add(link)
            pdfs.append(link)

    if not pdfs:
        print("页面上没有找到 PDF 链接。")
        return []
    print(f"找到 {len(pdfs)} 个 PDF 链接：")
    for i, link in enumerate(pdfs, 1):
        print(f"  {i}. {link}")
    print("开始下载 ...")
    saved = [download(link, outdir, session) for link in pdfs]
    ok = [p for p in saved if p]
    print(f"\n共 {len(pdfs)} 个，成功 {len(ok)} 个，保存目录: {outdir}")
    return ok


def main():
    ap = argparse.ArgumentParser(description="下载网页中的 PDF")
    ap.add_argument("url")
    ap.add_argument("--out", default=None)
    ap.add_argument("--pages", type=int, default=1, help="分页抓取的最大页数")
    ap.add_argument("--pdf-only", action="store_true", default=True)
    args = ap.parse_args()
    sys.exit(0 if run(args.url, args.out, pages=args.pages) else 1)


if __name__ == "__main__":
    main()
