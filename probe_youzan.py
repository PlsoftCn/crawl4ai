# -*- coding: utf-8 -*-
"""有赞课程音频抓取 —— 第一步：只探测，不下载。

作用：
1. 用系统 Edge + 独立持久化配置目录打开课程页（首次需手动登录一次）。
2. 监听全部网络请求，记录音频/媒体请求与课时相关 JSON 接口。
3. 等待用户登录完成信号（probe_output/login_done.flag）后，
   扫描页面目录结构、截图、存 HTML，并尝试点开第一期，抓真实音频地址。
4. 结果写入 youzan_audio/_probe/，供决定全量下载方案。

运行：
    .venv\\Scripts\\python.exe probe_youzan.py
"""
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = Path(__file__).resolve().parent
OUT = BASE / "youzan_audio" / "_probe"
PROFILE = BASE / ".youzan-profile"
COURSE_URL = (
    "https://shop133474540.youzan.com/wscvis/course/detail/3nh2btv8qalastt"
    "?kdt_id=133282372&qr=paidcolumn_3nh2btv8qalastt"
    "&banner_id=f.122842169~image_ad.53~0~j9Mrx9GX"
    "&reft=1796491580481_1796798880849&spm=f.122841077_f.122842169"
)
FLAG = OUT / "login_done.flag"
STATUS = OUT / "status.json"

MEDIA_URL_RE = re.compile(r"\.(mp3|m4a|aac|wav|ogg|ts|m3u8|mp4)(\?|$)", re.I)
API_KW_RE = re.compile(
    r"(lesson|course|column|audio|media|chapter|catalog|detail|list|play|voice|sound)",
    re.I,
)
CATALOG_TEXT_RE = re.compile(r"(20\d{2}|第?\s*\d{1,2}\s*期|听力|音频|课时|专辑)")

OUT.mkdir(parents=True, exist_ok=True)


def set_status(phase: str, message: str = ""):
    data = {"phase": phase, "message": message, "ts": datetime.now().isoformat(timespec="seconds")}
    STATUS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[status] {phase}: {message}", flush=True)


def main():
    records = []  # 网络请求记录（含 response 对象引用，稍后补 body）

    def on_request(req):
        try:
            records.append({
                "method": req.method,
                "url": req.url,
                "resource_type": req.resource_type,
                "status": None,
                "content_type": "",
                "response": None,
            })
        except Exception:
            pass

    def on_response(resp):
        try:
            for r in records:
                if r["url"] == resp.url and r["status"] is None:
                    r["status"] = resp.status
                    r["content_type"] = resp.headers.get("content-type", "")
                    r["response"] = resp
                    break
        except Exception:
            pass

    with sync_playwright() as p:
        set_status("launching", "启动独立 Edge 配置目录")
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE),
            channel="msedge",
            headless=False,
            viewport=None,
            args=[
                "--start-maximized",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        context.on("request", on_request)
        context.on("response", on_response)

        page = context.pages[0] if context.pages else context.new_page()
        set_status("opening", "打开课程页")
        page.goto(COURSE_URL, wait_until="domcontentloaded", timeout=60000)

        # 等待登录信号文件；最多 300 秒
        set_status("waiting_login", "请在弹出的 Edge 中登录有赞，完成后脚本自动继续（或手动创建 login_done.flag）")
        deadline = time.time() + 300
        while time.time() < deadline:
            if FLAG.exists():
                break
            time.sleep(2)
        if not FLAG.exists():
            set_status("waiting_login", "等待超时，仍继续探测（可能未登录）")
        else:
            set_status("login_done", "收到登录完成信号")
        time.sleep(6)  # 等目录接口渲染

        # 1) 截图 + HTML
        try:
            page.screenshot(path=str(OUT / "01_course_page.png"), full_page=True)
            (OUT / "01_course_page.html").write_text(page.content(), encoding="utf-8")
        except Exception as e:
            print("截图/HTML 保存失败:", e, flush=True)

        # 2) 扫描目录候选元素
        catalog = page.evaluate(
            """() => {
                const out = [];
                const seen = new Set();
                document.querySelectorAll('a,div,li,span,button,p').forEach(el => {
                    const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                    if (!t || t.length > 100 || el.children.length > 4) return;
                    if (!/(20\\d{2}|第?\\s*\\d{1,2}\\s*期|听力|音频|课时|专辑)/.test(t)) return;
                    const key = t + '|' + el.tagName;
                    if (seen.has(key)) return;
                    seen.add(key);
                    out.push({
                        tag: el.tagName,
                        text: t,
                        cls: (el.className && el.className.toString) ? el.className.toString().slice(0, 150) : '',
                        id: el.id || '',
                        href: el.getAttribute('href') || ''
                    });
                });
                return out.slice(0, 120);
            }"""
        )
        (OUT / "02_catalog_candidates.json").write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[catalog] 候选目录元素 {len(catalog)} 个", flush=True)

        # 3) 尝试点开第一个“年份/期数”候选
        click_info = {"attempted": False, "clicked_text": "", "error": ""}
        try:
            loc = page.get_by_text(re.compile(r"20\d{2}"), exact=False).first
            loc.wait_for(state="visible", timeout=10000)
            click_info["attempted"] = True
            click_info["clicked_text"] = (loc.inner_text() or "")[:80]
            loc.scroll_into_view_if_needed(timeout=5000)
            loc.click(timeout=8000)
            set_status("clicking_first", f"已点击: {click_info['clicked_text']}")
            time.sleep(20)  # 等播放器与音频请求
        except Exception as e:
            click_info["error"] = repr(e)
            print("[click] 点击第一期失败:", e, flush=True)

        try:
            page.screenshot(path=str(OUT / "03_after_click_first.png"), full_page=True)
            (OUT / "03_after_click_first.html").write_text(page.content(), encoding="utf-8")
        except Exception:
            pass

        # 4) 检查页面内 audio/video 元素
        media_elements = page.evaluate(
            """() => Array.from(document.querySelectorAll('audio,video')).map(el => ({
                tag: el.tagName, src: el.src || '', currentSrc: el.currentSrc || '',
                duration: el.duration || null, paused: el.paused
            }))"""
        )
        (OUT / "04_media_elements.json").write_text(
            json.dumps(media_elements, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 5) 汇总网络请求：媒体 + 课时相关接口；JSON 接口尝试存 body
        media_reqs, api_reqs = [], []
        for r in records:
            u = r["url"]
            ct = r["content_type"] or ""
            is_media = (
                r["resource_type"] == "media"
                or bool(MEDIA_URL_RE.search(u))
                or ct.startswith("audio/")
                or ct.startswith("video/")
            )
            is_api = r["resource_type"] in ("xhr", "fetch") and bool(API_KW_RE.search(u))
            item = {k: v for k, v in r.items() if k != "response"}
            if is_media:
                media_reqs.append(item)
            if is_api:
                body_preview = ""
                try:
                    resp = r["response"]
                    if resp is not None and "json" in ct.lower():
                        body_preview = resp.text()[:200000]
                except Exception:
                    body_preview = ""
                item["body_preview"] = body_preview
                api_reqs.append(item)

        (OUT / "05_media_requests.json").write_text(
            json.dumps(media_reqs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (OUT / "06_api_candidates.json").write_text(
            json.dumps(api_reqs, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 6) 保存登录态，供全量脚本复用
        try:
            context.storage_state(path=str(OUT / "07_storage_state.json"))
        except Exception as e:
            print("storage_state 保存失败:", e, flush=True)

        summary = {
            "catalog_count": len(catalog),
            "click": click_info,
            "media_elements": media_elements,
            "media_request_count": len(media_reqs),
            "api_candidate_count": len(api_reqs),
            "media_urls": [m["url"] for m in media_reqs[:30]],
            "api_urls": [a["url"] for a in api_reqs[:30]],
        }
        (OUT / "08_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        set_status("done", "探测完成，结果见 youzan_audio/_probe/08_summary.json")
        print("=" * 60, flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)

        context.close()


if __name__ == "__main__":
    sys.exit(main())
