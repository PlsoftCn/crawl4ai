# -*- coding: utf-8 -*-
"""Crawl4AI 简交互入口：直接输入网址即可抓取，转成 Markdown 输出并保存。

用法（在 启动crawl4ai.bat 里自动进入，也可单独运行）：
    网址                        -> 抓取并输出 Markdown
    www.xxx.com                 -> 自动补 https://
    网址 -o html                -> 其余参数原样透传给 crwl
    help / exit / !命令          -> 帮助 / 退出 / 执行普通命令
"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).resolve().parent
CRWL = BASE / ".venv" / "Scripts" / "crwl.exe"
OUTDIR = BASE / "crawl_output"

URL_RE = re.compile(r"^https?://", re.I)
DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9\-.]*\.[a-z]{2,}(:\d+)?(/.*)?$", re.I)


def normalize(line):
    """返回 (url 或 None, 透传参数列表, 指定文件名或 None)。"""
    target = None
    if ">" in line:
        line, _, name = line.partition(">")
        target = name.strip().strip('"').strip() or None
        if target and not target.lower().endswith((".md", ".markdown")):
            target += ".md"
    parts = line.split()
    if not parts:
        return None, [], target
    head, rest = parts[0], parts[1:]
    if URL_RE.match(head):
        return head, rest, target
    if DOMAIN_RE.match(head):
        return "https://" + head, rest, target
    return None, rest, target


def safe_name(url):
    host = urlparse(url).netloc or "page"
    host = re.sub(r"[^\w.\-]", "_", host)
    return f"{time.strftime('%Y%m%d-%H%M%S')}_{host}.md"


def crawl(url, extra, target=None):
    args = [str(CRWL), url, "-o", "markdown", *extra]
    print(f"\n>>> 抓取 {url} ...\n", flush=True)
    started = time.time()
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except FileNotFoundError:
        print("[错误] 找不到 crwl.exe，虚拟环境可能已损坏。")
        return
    out = (proc.stdout or "") + (proc.stderr or "")
    print(out.rstrip())
    cost = time.time() - started
    if proc.returncode != 0:
        print(f"\n[失败] 耗时 {cost:.1f}s，退出码 {proc.returncode}")
        return
    OUTDIR.mkdir(exist_ok=True)
    path = OUTDIR / (target or safe_name(url))
    path.write_text(out, encoding="utf-8")
    print(f"\n[完成] 耗时 {cost:.1f}s  已保存: {path}")


def run_pdf_download(arg):
    """调用 download_pdfs.py 的下载流程，支持 “--pages N” 分页。"""
    try:
        import download_pdfs
    except Exception as exc:
        print(f"[错误] 找不到 download_pdfs.py: {exc}")
        return
    pages = 1
    m = re.search(r"--pages\s+(\d+)", arg)
    if m:
        pages = max(1, int(m.group(1)))
        arg = arg[:m.start()].strip()
    saved = download_pdfs.run(arg, pages=pages)
    if saved:
        print(f"共保存 {len(saved)} 个 PDF。")


def banner():
    print("=" * 60)
    print(" Crawl4AI 0.9.6  -  直接输入网址即可抓取")
    print("=" * 60)
    print("  example.com                 抓取并转 Markdown")
    print("  example.com > 我的笔记.md     指定输出文件名")
    print("  https://example.com -o html 附加参数透传给 crwl")
    print("  pdf https://某页面           下载该页面上的所有 PDF 附件")
    print("  pdf https://某页面 --pages 5 分页抓取：顺着“下一页”连抓 5 页")
    print("  教材 <链接或contentId>        下载智慧教育平台的教材 PDF")
    print("  pdf https://xxx.pdf         直接下载 PDF 文件")
    print("  !crwl --help                执行普通命令（前面加 !）")
    print("  help / exit                 帮助 / 退出")
    print("=" * 60)


def main():
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")
    banner()
    while True:
        try:
            line = input("\n网址> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not line:
            continue
        low = line.lower()
        if low in ("exit", "quit", "q"):
            return
        if low in ("help", "?", "h"):
            banner()
            continue
        if line.startswith("!"):
            subprocess.run(line[1:], shell=True)
            continue
        # 教材：智慧教育平台教材下载
        if low.startswith(("教材 ", "book ")):
            arg = line.split(None, 1)[1].strip()
            m = re.search(r"contentId=([0-9a-f\-]{36})", arg, re.I)
            cid = m.group(1) if m else arg
            subprocess.run([sys.executable, str(BASE / "smartedu_pdf.py"), cid])
            continue
        # pdf 命令：从页面抓取所有 PDF 附件下载到本地
        if low.startswith(("pdf ", "dl ")):
            arg = line.split(None, 1)[1].strip()
            if not arg:
                print("用法: pdf <网页地址>   或   pdf <pdf直链>")
                continue
            run_pdf_download(arg)
            continue
        url, extra, target = normalize(line)
        if url:
            crawl(url, extra, target)
            continue
        # 不是网址：当作普通命令执行
        subprocess.run(line, shell=True)


if __name__ == "__main__":
    main()
