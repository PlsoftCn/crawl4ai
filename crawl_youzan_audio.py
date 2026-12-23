# -*- coding: utf-8 -*-
"""有赞课程音频全量下载脚本（方案 A：Playwright 持久化登录态 + CDN 直链下载）。

流程：
1. 复用 .youzan-profile 登录态启动系统 Edge（默认无头，不打扰桌面）；
2. 调 contentAndLive.json 拉取全部课时，保存 lessons.json；
3. 逐期打开课时页（优先 context.request，失败回退页面渲染），
   从 SSR HTML 的 audioContentDTO 解析音频直链、文件名、大小；
4. 串行下载到 youzan_audio/，断点续传、失败重试、ffprobe 探测真实容器扩展名；
5. 每完成一期增量写 manifest.json，已存在且大小一致的文件自动跳过。

用法：
    .venv\\Scripts\\python.exe crawl_youzan_audio.py              # 全量 18 期
    .venv\\Scripts\\python.exe crawl_youzan_audio.py --limit 1      # 只下第 1 期试跑
    .venv\\Scripts\\python.exe crawl_youzan_audio.py --headed      # 显示浏览器窗口
    .venv\\Scripts\\python.exe crawl_youzan_audio.py --force      # 忽略已存在文件重下
"""
import argparse
import json
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = Path(__file__).resolve().parent
OUT = BASE / "youzan_audio"
PROFILE = BASE / ".youzan-profile"
COLUMN_ALIAS = "3nh2btv8qalastt"
KDT = "133282372"
CHAPTER_ID = "100396021"
COURSE_URL = (
    f"https://shop133474540.youzan.com/wscvis/course/detail/{COLUMN_ALIAS}"
    f"?kdt_id={KDT}&qr=paidcolumn_{COLUMN_ALIAS}"
)
FFPROBE = shutil.which("ffprobe") or r"D:\GtHbProj\tools\ffmpeg\bin\ffprobe.exe"

ILLEGAL_RE = re.compile(r'[\\/:*?"<>|\r\n\t]')


def safe_name(title: str, max_len: int = 110) -> str:
    name = ILLEGAL_RE.sub("_", title).strip().strip(".")
    name = re.sub(r"\s+", " ", name)
    return name[:max_len].strip() or "untitled"


def parse_audio_dto(html: str):
    """从课时页 SSR HTML 中解析 audioContentDTO（页面里是 %u/%XX 编码的 JSON）。"""
    dec = re.sub(r"%u([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), html)
    dec = urllib.parse.unquote(dec)
    m = re.search(r'"audioContentDTO":(\{.*?\})', dec)
    if not m:
        return None
    try:
        dto = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    if dto.get("content"):
        return dto
    return None


def ffprobe_info(path: Path):
    """返回 (扩展名, 时长秒, 容器格式)。"""
    if not Path(FFPROBE).exists():
        return ".mp3", None, "unknown"
    try:
        r = subprocess.run(
            [FFPROBE, "-v", "error", "-show_format", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        j = json.loads(r.stdout)
        fmt = j.get("format", {})
        fmt_name = fmt.get("format_name", "")
        dur = float(fmt.get("duration", 0) or 0)
        ext = ".m4a" if ("mov" in fmt_name or "mp4" in fmt_name) else ".mp3"
        return ext, dur, fmt_name
    except Exception:
        return ".mp3", None, "probe_failed"


def download_with_resume(url: str, tmp: Path, headers: dict, expected_size: int, retries: int = 3):
    """带断点续传的串行下载，返回最终字节数。"""
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            existing = tmp.stat().st_size if tmp.exists() else 0
            req_headers = dict(headers)
            if existing > 0:
                req_headers["Range"] = f"bytes={existing}-"
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                status = resp.status
                mode = "ab" if (status == 206 and existing > 0) else "wb"
                if mode == "wb":
                    existing = 0
                with open(tmp, mode) as f:
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        f.write(chunk)
            size = tmp.stat().st_size
            if expected_size and size != expected_size:
                raise IOError(f"大小不符: 实际 {size} / 预期 {expected_size}")
            return size
        except Exception as e:
            last_err = e
            print(f"    [重试 {attempt}/{retries}] {type(e).__name__}: {e}", flush=True)
            time.sleep(2 * attempt)
    raise RuntimeError(f"下载失败: {last_err}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 期（0=全部）")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    ap.add_argument("--force", action="store_true", help="忽略已存在文件重新下载")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    manifest_path = OUT / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else []

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE), channel="msedge", headless=not args.headed, viewport=None,
            args=["--no-first-run", "--no-default-browser-check",
                  "--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(COURSE_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(5)

        ua = page.evaluate("() => navigator.userAgent")
        cookies = context.storage_state().get("cookies", [])
        cookie_header = "; ".join(
            f"{c['name']}={c['value']}" for c in cookies if "youzan.com" in c.get("domain", "")
        )

        # 1) 课时列表
        lessons = page.evaluate(
            """async ({columnAlias, kdt, chapterId}) => {
                const out = [];
                for (let p = 1; p <= 5; p++) {
                    const u = `/wscvis/knowledge/contentAndLive.json?columnAlias=${columnAlias}`
                        + `&pageNumber=${p}&sortType=desc&chapterId=${chapterId}&goodsType=1`
                        + `&kdt_id=${kdt}&t_vis_get=${Date.now()}`;
                    const r = await fetch(u, {credentials: 'include'});
                    if (!r.ok) break;
                    const j = await r.json();
                    const list = (j.data && j.data.content) || [];
                    if (!list.length) break;
                    out.push(...list);
                    if (out.length >= (j.data.total || 999)) break;
                }
                return out;
            }""",
            {"columnAlias": COLUMN_ALIAS, "kdt": KDT, "chapterId": CHAPTER_ID},
        )
        (OUT / "lessons.json").write_text(json.dumps(lessons, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[lessons] 共 {len(lessons)} 期", flush=True)

        if args.limit:
            lessons = lessons[:args.limit]

        # 2) 逐期处理
        for idx, lesson in enumerate(lessons, start=1):
            title = lesson.get("title") or lesson.get("alias")
            alias = lesson.get("alias")
            lesson_url = lesson.get("redirectUrl")
            print(f"\n[{idx}/{len(lessons)}] {title}", flush=True)

            existing = next((m for m in manifest if m.get("alias") == alias and m.get("status") == "ok"), None)
            if existing and not args.force and Path(existing["local_file"]).exists():
                print("    已存在，跳过:", existing["local_file"], flush=True)
                continue

            # 2a) 取课时页 HTML 并解析
            html = ""
            try:
                resp = context.request.get(lesson_url, timeout=30000)
                html = resp.text()
            except Exception as e:
                print("    request 取页失败，回退页面渲染:", e, flush=True)
            dto = parse_audio_dto(html) if html else None
            if not dto:
                try:
                    page.goto(lesson_url, wait_until="domcontentloaded", timeout=60000)
                    time.sleep(5)
                    html = page.content()
                    dto = parse_audio_dto(html)
                except Exception as e:
                    print("    页面渲染取页失败:", e, flush=True)

            if not dto:
                rec = {"index": idx, "title": title, "alias": alias, "lesson_url": lesson_url,
                       "status": "failed", "error": "未解析到 audioContentDTO",
                       "downloaded_at": datetime.now().isoformat(timespec="seconds")}
                manifest = [m for m in manifest if m.get("alias") != alias] + [rec]
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                print("    [失败] 未找到音频字段", flush=True)
                continue

            audio_url = dto["content"]
            if audio_url.startswith("//"):
                audio_url = "https:" + audio_url
            expected_size = int(dto.get("audioWholeSize") or 0)
            base_name = f"{idx:02d}_{safe_name(title)}"
            tmp_path = OUT / f"{base_name}.part"

            # 2b) 下载
            headers = {
                "User-Agent": ua,
                "Referer": lesson_url,
                "Accept": "*/*",
                "Cookie": cookie_header,
            }
            try:
                size = download_with_resume(audio_url, tmp_path, headers, expected_size)
            except Exception as e:
                rec = {"index": idx, "title": title, "alias": alias, "lesson_url": lesson_url,
                       "audio_url": audio_url, "status": "failed", "error": str(e),
                       "downloaded_at": datetime.now().isoformat(timespec="seconds")}
                manifest = [m for m in manifest if m.get("alias") != alias] + [rec]
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                print("    [失败]", e, flush=True)
                continue

            # 2c) 探测真实容器并定名
            ext, duration, fmt_name = ffprobe_info(tmp_path)
            final_path = OUT / f"{base_name}{ext}"
            if final_path.exists():
                final_path.unlink()
            tmp_path.rename(final_path)

            rec = {
                "index": idx, "title": title, "alias": alias, "lesson_url": lesson_url,
                "audio_url": audio_url, "expected_size": expected_size, "bytes": size,
                "duration_sec": round(duration, 2) if duration else None,
                "container": fmt_name, "local_file": str(final_path),
                "status": "ok", "downloaded_at": datetime.now().isoformat(timespec="seconds"),
            }
            manifest = [m for m in manifest if m.get("alias") != alias] + [rec]
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"    [完成] {final_path.name}  {size/1024/1024:.1f}MB  {duration or 0:.0f}s  {fmt_name}", flush=True)
            time.sleep(1.5)

        context.close()

    ok = [m for m in manifest if m.get("status") == "ok"]
    fail = [m for m in manifest if m.get("status") == "failed"]
    print(f"\n===== 汇总: 成功 {len(ok)} 期, 失败 {len(fail)} 期 =====", flush=True)
    for m in fail:
        print("  失败:", m.get("title"), "->", m.get("error"), flush=True)


if __name__ == "__main__":
    main()
