# -*- coding: utf-8 -*-
"""有赞课程音频抓取 —— 第二步：打开单期课时页，抓音频真实地址。

前置：probe_youzan.py 已完成登录，.youzan-profile 已保存登录态。
本脚本：
1. 复用登录态，重新拉取 18 期课时列表并保存 lessons.json；
2. 打开第一期 contentshow 页面，监听全部请求；
3. 尝试点击播放按钮 / 调用 audio.play()，触发音频请求；
4. 保存媒体请求、全部 JSON 接口响应、截图、audio 元素信息。
不下载音频文件。
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = Path(__file__).resolve().parent
OUT = BASE / "youzan_audio" / "_probe2"
PROFILE = BASE / ".youzan-profile"
COLUMN_ALIAS = "3nh2btv8qalastt"
KDT = "133282372"
CHAPTER_ID = "100396021"
COURSE_URL = (
    f"https://shop133474540.youzan.com/wscvis/course/detail/{COLUMN_ALIAS}"
    f"?kdt_id={KDT}&qr=paidcolumn_{COLUMN_ALIAS}"
)
OUT.mkdir(parents=True, exist_ok=True)

MEDIA_URL_RE = re.compile(r"\.(mp3|m4a|aac|wav|ogg|ts|m3u8|mp4)(\?|$)", re.I)


def set_status(phase, message=""):
    (OUT / "status.json").write_text(
        json.dumps({"phase": phase, "message": message, "ts": datetime.now().isoformat(timespec="seconds")},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[status] {phase}: {message}", flush=True)


def main():
    records = []

    def on_response(resp):
        try:
            records.append({
                "url": resp.url,
                "method": resp.request.method,
                "resource_type": resp.request.resource_type,
                "status": resp.status,
                "content_type": resp.headers.get("content-type", ""),
                "response": resp,
            })
        except Exception:
            pass

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE), channel="msedge", headless=False, viewport=None,
            args=["--start-maximized", "--no-first-run", "--no-default-browser-check",
                  "--disable-blink-features=AutomationControlled"],
        )
        context.on("response", on_response)
        page = context.pages[0] if context.pages else context.new_page()

        set_status("open_course", "打开课程页")
        page.goto(COURSE_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(5)

        # 1) 拉取全部课时列表
        set_status("fetch_lessons", "拉取课时列表")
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

        if not lessons:
            set_status("error", "未取到课时列表，可能登录态失效")
            context.close()
            return

        first = lessons[0]
        target_url = first["redirectUrl"]
        set_status("open_lesson", f"打开第一期: {first['title']}")
        print("[lesson]", first["title"], target_url, flush=True)
        page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(8)

        # 2) 尝试触发播放
        play_log = []
        # 2a) 页面内 audio/video 元素
        try:
            page.evaluate("""() => { const a=document.querySelector('audio,video'); if(a){a.muted=true; a.play().catch(()=>{});} }""")
        except Exception:
            pass
        # 2b) 点击常见播放按钮
        for sel in ['[class*="play-btn"]', '[class*="playButton"]', '[class*="player"] [class*="play"]',
                    'button[aria-label*="播放"]', '[aria-label*="播放"]', '[title*="播放"]',
                    '[class*="play"]']:
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible(timeout=1500):
                    loc.click(timeout=3000)
                    play_log.append(f"clicked: {sel}")
                    print("[play] clicked", sel, flush=True)
                    time.sleep(3)
                    break
            except Exception as e:
                play_log.append(f"fail {sel}: {type(e).__name__}")

        # 3) 等待媒体请求出现（最多 30 秒）
        set_status("wait_media", "等待音频请求")
        deadline = time.time() + 30
        while time.time() < deadline:
            if any(r["resource_type"] == "media" or MEDIA_URL_RE.search(r["url"])
                   or r["content_type"].startswith("audio/") for r in records):
                break
            time.sleep(1)
        time.sleep(5)  # 多收一点请求

        try:
            page.screenshot(path=str(OUT / "01_lesson_page.png"), full_page=True)
            (OUT / "01_lesson_page.html").write_text(page.content(), encoding="utf-8")
        except Exception:
            pass

        media_elements = page.evaluate(
            """() => Array.from(document.querySelectorAll('audio,video')).map(el => ({
                tag: el.tagName, src: el.src || '', currentSrc: el.currentSrc || '',
                duration: el.duration || null, paused: el.paused,
                readyState: el.readyState
            }))"""
        )
        (OUT / "02_media_elements.json").write_text(
            json.dumps(media_elements, ensure_ascii=False, indent=2), encoding="utf-8")

        # 4) 汇总请求；JSON 响应补 body
        media_reqs, json_reqs = [], []
        for r in records:
            is_media = (r["resource_type"] == "media" or bool(MEDIA_URL_RE.search(r["url"]))
                        or r["content_type"].startswith("audio/") or r["content_type"].startswith("video/"))
            item = {k: v for k, v in r.items() if k != "response"}
            if is_media:
                media_reqs.append(item)
            if "json" in r["content_type"].lower():
                try:
                    item["body"] = r["response"].text()[:300000]
                except Exception:
                    item["body"] = ""
                json_reqs.append(item)

        (OUT / "03_media_requests.json").write_text(
            json.dumps(media_reqs, ensure_ascii=False, indent=2), encoding="utf-8")
        (OUT / "04_json_requests.json").write_text(
            json.dumps(json_reqs, ensure_ascii=False, indent=2), encoding="utf-8")

        try:
            context.storage_state(path=str(OUT / "05_storage_state.json"))
        except Exception:
            pass

        summary = {
            "lesson_count": len(lessons),
            "first_lesson": {"title": first["title"], "alias": first["alias"], "url": target_url},
            "play_log": play_log,
            "media_elements": media_elements,
            "media_requests": media_reqs,
            "json_request_urls": [j["url"] for j in json_reqs],
        }
        (OUT / "06_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        set_status("done", "第二步探测完成")
        print("=" * 60)
        print(json.dumps(summary, ensure_ascii=False, indent=2)[:6000], flush=True)
        context.close()


if __name__ == "__main__":
    main()
