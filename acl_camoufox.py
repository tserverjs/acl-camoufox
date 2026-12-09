#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ACLClouds · Discord Bots 自动登录 + 自动续期 + 企业微信通知（Camoufox 版）
================================================================================

功能流程
--------
1. 打开 https://aclclouds.com/auth/login ，输入用户名 / 密码登录
   （站点自带图片点选人机验证：本地 OCR 自动通过，失败自动换题重试）
2. 登录成功后进入左侧 Servers 菜单下的「Discord bots」页面（/dashboard/bots）
3. 抓取该页面全部 bot 信息（名称 / 计划 / 状态 / 续期日期）
4. 只要 status == Suspended（含各语言等价文案），就点该行的 Manage 进入详情页
5. 在详情页点「Renew for free」按钮完成免费续期
   （如弹出续期专用人机验证弹窗，同样自动 OCR 通过）
6. 续期成功后重新读取该 bot 的最新状态与续期到期时间
7. 把「服务器（bot）信息 + 续期时间 + 本次执行结果」推送企业微信机器人

设计要点
--------
* 浏览器引擎 Camoufox（开源、免费、无需 license key，Firefox 内核反指纹）
* 浏览器语言锁定英文：locale=en-US + intl.locale.requested=en-US
  + 并在 localStorage 里写入 selectedLanguage=en，强制站点 UI 走英文
  （站点 UI 语言默认按 navigator.language 探测，不锁会退回法语 / 中文）
* 人机验证（ACLClouds 自研 cap 风格点选题）：tesseract OCR + 图片降噪放大
* 关键节点自动截图，GitHub Actions 里作为 Artifacts 上传，便于排错
* 看门狗线程：超过 WATCHDOG_SECONDS 强制中止并推送企微告警，避免卡死烧额度

环境变量
--------
ACL_USERNAME        必填  ACLClouds 账号（邮箱或用户名）
ACL_PASSWORD        必填  ACLClouds 密码
WECHAT_WEBHOOK_KEY  可选  企业微信机器人 key（不填只打印日志）
ACL_LOGIN_URL       可选  登录地址，默认 https://aclclouds.com/auth/login
ACL_BOTS_URL        可选  bot 列表地址，默认 https://aclclouds.com/dashboard/bots
BOT_NAME_FILTER     可选  只处理名称包含该子串的 bot（逗号分隔多个）
DRY_RUN             可选  true 时只走流程不真的点续期（联调用）
PROXY_SERVER        可选  socks5://host:port 之类的代理
HEADLESS            可选  virtual(默认) / true / false
ENABLE_VIDEO        可选  true/false，是否录屏（需 playwright ffmpeg）
WATCHDOG_SECONDS    可选  硬超时，默认 900
"""

import os
import sys
import time
import json
import base64
import glob
import shutil
import threading
import subprocess
import traceback
from datetime import datetime, timezone, timedelta
from io import BytesIO
from urllib.parse import urljoin

import requests
from camoufox.sync_api import Camoufox

# ==================== 配置 ====================
ACCOUNT_USER = os.getenv("ACL_USERNAME", "").strip()
ACCOUNT_PASS = os.getenv("ACL_PASSWORD", "").strip()
WECHAT_WEBHOOK_KEY = os.getenv("WECHAT_WEBHOOK_KEY", "").strip()

LOGIN_URL = os.getenv("ACL_LOGIN_URL", "https://aclclouds.com/auth/login").strip()
BOTS_URL = os.getenv("ACL_BOTS_URL", "https://aclclouds.com/dashboard/bots").strip()
SITE_ORIGIN = "https://aclclouds.com"

BOT_NAME_FILTER = [s.strip().lower() for s in os.getenv("BOT_NAME_FILTER", "").split(",") if s.strip()]
DRY_RUN = os.getenv("DRY_RUN", "").strip().lower() in ("1", "true", "yes", "on")

PROXY_SERVER = os.getenv("PROXY_SERVER", "").strip()
HEADLESS = os.getenv("HEADLESS", "virtual").strip()
ENABLE_VIDEO = os.getenv("ENABLE_VIDEO", "true").strip().lower() not in ("0", "false", "no", "off")
WATCHDOG_SECONDS = int(os.getenv("WATCHDOG_SECONDS", "900") or 900)

# 🔑 浏览器语言固定英文（站点 UI + navigator.language + Accept-Language 全一致）
CAMOUFOX_LOCALE = "en-US"
CAMOUFOX_OS = os.getenv("CAMOUFOX_OS", "windows").strip() or "windows"

SCREENSHOT_DIR = "screenshots"
VIDEO_DIR = "videos"
os.makedirs(SCREENSHOT_DIR, exist_ok=True)
os.makedirs(VIDEO_DIR, exist_ok=True)

# 视为「需要续期」的状态文案（站点支持 fr/en/de/es/it/pt/ru 七种语言）
SUSPENDED_WORDS = [
    "suspended", "suspendu", "suspendido", "gesperrt", "sospeso",
    "suspenso", "приостановлен", "suspend",
]

# 续期成功文案
RENEW_OK_WORDS = [
    "renewed", "renouvelé", "renovado", "verlängert", "rinnovato",
    "продлён", "renewal successful", "success",
]
# 续期失败 / 暂不可续期文案
RENEW_FAIL_WORDS = [
    "not available", "available in", "disponible dans", "disponible en",
    "erreur", "error", "failed", "échec", "impossible", "too many attempts",
    "trop de tentatives", "session expired",
]

# 运行期全局状态（用于最终汇总）
STATE = {
    "logged_in": False,
    "bots": [],
    "renewals": [],
    "notes": [],
    "errors": [],
    "wechat_ok": None,
}


# ==================== 基础工具 ====================
def log(msg: str = "") -> None:
    print(msg, flush=True)


def beijing_now_str() -> str:
    return datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def die(msg: str) -> None:
    log(f"❌ {msg}")
    STATE["errors"].append(msg)
    raise SystemExit(0)


def shot(page, name: str) -> str:
    """关键节点截图（失败不抛错）"""
    if page is None:
        return ""
    try:
        path = os.path.join(SCREENSHOT_DIR, f"{int(time.time())}_{name}.png")
        page.screenshot(path=path, full_page=False)
        log(f"📷 截图: {path}")
        return path
    except Exception as e:  # noqa: BLE001
        log(f"📷 截图失败({name}): {e}")
        return ""


def safe_text(loc, default: str = "") -> str:
    try:
        t = loc.inner_text(timeout=2000)
        return (t or "").strip()
    except Exception:  # noqa: BLE001
        return default


def body_text(page) -> str:
    try:
        return (page.inner_text("body", timeout=8000) or "")
    except Exception:  # noqa: BLE001
        return ""


def wait_any(page, candidates, timeout_ms: int = 15000):
    """
    依次尝试一组选择器，返回第一个可见的 locator（找不到返回 None）。
    candidates 元素可以是 str 选择器，也可以是 (kind, value)：
      ("text", "Renew for free") / ("role", "button|Renew for free")
    """
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        for cand in candidates:
            try:
                if isinstance(cand, str):
                    loc = page.locator(cand).first
                else:
                    kind, value = cand
                    if kind == "text":
                        loc = page.get_by_text(value, exact=False).first
                    elif kind == "role":
                        role, name = value.split("|", 1)
                        loc = page.get_by_role(role, name=name, exact=False).first
                    else:
                        continue
                if loc.count() > 0 and loc.is_visible():
                    return loc
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.4)
    return None


# ==================== 企业微信 ====================
def _split_text(content: str, limit: int = 1800) -> list:
    """
    企业微信 text 类型单条上限 2048 字节（UTF-8），中文约 3 字节/字，
    所以按 1800 字节保守切。

    切分优先落在「空行」这个块边界上（一个 bot / 一条结果就是一块），
    块本身超长时才退化成按行切，尽力避免把一个 bot 的信息拆到两条消息里。
    """
    def pack(pieces, sep="\n\n"):
        out, buf, size = [], [], 0
        seplen = len(sep.encode("utf-8"))
        for piece in pieces:
            b = len(piece.encode("utf-8")) + seplen
            if size + b > limit and buf:
                out.append(sep.join(buf))
                buf, size = [piece], b
            else:
                buf.append(piece)
                size += b
        if buf:
            out.append(sep.join(buf))
        return [c for c in out if c.strip()]

    blocks = content.split("\n\n")
    if all(len(b.encode("utf-8")) <= limit for b in blocks):
        return pack(blocks) or [content]

    # 有超大块：退化成按行切整篇，保证一定能装进单条
    return pack(content.split("\n"), sep="\n") or [content]


def send_wechat(content: str) -> bool:
    """
    推送企业微信机器人，使用 **text 纯文本** 格式（不用 markdown / 不用 <font> 标签）。
    text 单条上限 2048 字节，超长自动按行拆成多条依次发送。
    """
    if not WECHAT_WEBHOOK_KEY:
        log("ℹ️ 未配置 WECHAT_WEBHOOK_KEY，跳过企业微信推送")
        log("----- 消息全文 -----")
        log(content)
        log("-------------------")
        STATE["wechat_ok"] = None
        return False

    url = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WECHAT_WEBHOOK_KEY}"
    chunks = _split_text(content)
    if len(chunks) > 1:
        log(f"ℹ️ 消息共 {len(content.encode('utf-8'))} 字节，超过 text 单条上限，拆成 {len(chunks)} 条发送")

    all_ok = True
    for idx, chunk in enumerate(chunks, 1):
        payload = {"msgtype": "text", "text": {"content": chunk}}
        sent = False
        for attempt in range(1, 4):
            try:
                r = requests.post(url, json=payload, timeout=15)
                try:
                    data = r.json()
                except Exception:  # noqa: BLE001
                    data = {}
                if data.get("errcode") == 0:
                    log(f"✅ 企业微信推送成功（第 {idx}/{len(chunks)} 条，第 {attempt} 次尝试）")
                    sent = True
                    break
                log(f"⚠️ 企业微信返回: {data}（第 {idx} 条，第 {attempt} 次）")
            except Exception as e:  # noqa: BLE001
                log(f"⚠️ 企业微信推送异常（第 {idx} 条，第 {attempt} 次）: {e}")
            time.sleep(2)
        if not sent:
            all_ok = False
        if idx < len(chunks):
            time.sleep(1)  # 多条之间稍作间隔，避免触发频控

    STATE["wechat_ok"] = all_ok
    return all_ok


# ==================== 人机验证（图片点选 OCR） ====================
def _ocr_backend():
    """返回 (可用?, 说明)。tesseract 缺失时降级提示。"""
    if shutil.which("tesseract") is None:
        return False, "未找到 tesseract 可执行文件"
    try:
        import pytesseract  # noqa: F401
        from PIL import Image  # noqa: F401
        return True, "tesseract + PIL 就绪"
    except Exception as e:  # noqa: BLE001
        return False, f"Python OCR 依赖缺失: {e}"


def _prep_for_ocr(img_bytes: bytes, threshold: int):
    """深色文字保留 + 4 倍放大：ACLClouds 的题图是浅底 + 深色粗体英文 + 彩色干扰点"""
    from PIL import Image

    img = Image.open(BytesIO(img_bytes)).convert("RGB")
    w, h = img.size
    cleaned = Image.new("L", (w, h), 255)
    px, cpx = img.load(), cleaned.load()
    for x in range(w):
        for y in range(h):
            r, g, b = px[x, y]
            cpx[x, y] = 0 if (r < threshold and g < threshold and b < threshold) else 255
    return cleaned.resize((w * 4, h * 4), Image.Resampling.LANCZOS)


_WHITELIST = ("-c tessedit_char_whitelist="
              "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_PSM_LIST = [f"--psm 7 {_WHITELIST}", f"--psm 8 {_WHITELIST}", f"--psm 6 {_WHITELIST}"]
_THRESHOLDS = [95, 115, 135, 160]


def ocr_candidates(img_bytes: bytes) -> list:
    """
    同一张图用「多阈值 × 多 PSM」识别，返回去重后的候选文本列表。
    单个组合容易把 r 认成 w / l 认成 I，多组合取并集后交给相似度打分过滤，鲁棒得多。
    """
    if not img_bytes:
        return []
    try:
        import pytesseract
    except Exception:  # noqa: BLE001
        return []

    seen, out = set(), []
    for th in _THRESHOLDS:
        try:
            im = _prep_for_ocr(img_bytes, th)
        except Exception:  # noqa: BLE001
            continue
        for cfg in _PSM_LIST:
            try:
                raw = pytesseract.image_to_string(im, lang="eng", config=cfg)
            except Exception:  # noqa: BLE001
                continue
            txt = "".join(ch for ch in (raw or "") if ch.isalnum())
            if len(txt) >= 2 and txt.lower() not in seen:
                seen.add(txt.lower())
                out.append(txt)
    # 长的优先（通常更完整）
    out.sort(key=len, reverse=True)
    return out[:8]


def _norm(s: str) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def _similarity(a: str, b: str) -> float:
    import difflib
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


# 题目的目标词来自站点固定词库（直接抓自 /auth/captcha/challenge 的真实样本）。
# OCR 对彩色干扰点容易误认 1~2 个字母，所以先「向词库吸附」再比对，稳定性远高于裸字符串比对。
CAPTCHA_VOCAB = [
    "ACLClouds", "Panel", "Discord", "Serveur", "Server", "VPS", "Bot",
    "Minecraft", "Navigateur", "Browser", "Fichier", "File", "Console",
    "Réseau", "Network", "Base", "Database", "Sauvegarde", "Backup",
    "Domaine", "Domain", "Compte", "Account", "Facture", "Invoice",
    "Support", "Ticket", "Nœud", "Node", "Cloud", "Python", "Node.js",
    "Java", "Rust", "Sécurité", "Security", "Serveur Discord",
]
# 中英法同义映射，保证 target 与选项即便语言不同也能对上
VOCAB_ALIASES = {
    "server": "serveur", "servers": "serveur", "serveurs": "serveur",
    "file": "fichier", "files": "fichier", "network": "réseau",
    "database": "base", "backup": "sauvegarde", "domain": "domaine",
    "account": "compte", "invoice": "facture", "node": "nœud",
    "browser": "navigateur", "security": "sécurité", "cloud": "cloud",
    "aclclouds": "aclclouds", "panel": "panel", "discord": "discord",
    "vps": "vps", "bot": "bot", "minecraft": "minecraft", "console": "console",
    "support": "support", "ticket": "ticket", "python": "python",
    "java": "java", "rust": "rust",
}


def _alias(word: str) -> str:
    w = _norm(word)
    return VOCAB_ALIASES.get(w, w)


def _snap_to_vocab(ocr_text: str):
    """把 OCR 结果吸附到最接近的词库词，返回 (词库词, 吸附置信度)"""
    if not ocr_text:
        return "", 0.0
    o = _norm(ocr_text)
    best, score = ocr_text, 0.0
    for word in CAPTCHA_VOCAB:
        s = _similarity(o, word)
        if s > score:
            best, score = word, s
    return best, score


def captcha_score(target: str, ocr_text: str) -> float:
    """
    综合打分：既比原始 OCR 文本，也比「吸附到词库后的词」，取高者。
    这样 `Seweur`（OCR 把 r 认成 w）也能命中 Serveur。
    """
    direct = _similarity(_alias(target), ocr_text)
    snapped, conf = _snap_to_vocab(ocr_text)
    via_vocab = _similarity(_alias(target), snapped) * max(conf, 0.5)
    # 目标本身也吸附一次，避免题干里带多余字符
    tgt_snapped, _ = _snap_to_vocab(target)
    via_tgt = _similarity(_alias(tgt_snapped), ocr_text) if tgt_snapped else 0.0
    return max(direct, via_vocab, via_tgt)


def download_option_image(page, src: str):
    """选项图片直接用浏览器上下文下载（带 cookie / csrf），也支持 data: URI"""
    if not src:
        return None
    try:
        if src.startswith("data:"):
            _, b64 = src.split(",", 1)
            return base64.b64decode(b64)
        full = src if src.startswith("http") else urljoin(SITE_ORIGIN, src)
        resp = page.context.request.get(full, timeout=20000)
        if not resp.ok:
            log(f"    ⚠️ 选项图片下载失败 HTTP {resp.status}")
            return None
        body = resp.body()
        return body if body and len(body) > 200 else None
    except Exception as e:  # noqa: BLE001
        log(f"    ⚠️ 选项图片下载异常: {e}")
        return None


def solve_captcha(page, scope_label: str = "login", max_rounds: int = 12) -> bool:
    """
    处理 ACLClouds 的人机验证。

    站点有 3 种实现（见 HumanCaptcha chunk）：
      1) 自研点选题：.auth-captcha-box  +  .auth-captcha-option 图片按钮
      2) cap-widget 自定义元素（Shadow DOM 复选框 + PoW）
      3) 无验证（captcha-disabled）
    本函数按 1 → 2 → 3 顺序自适应。
    """
    ok, why = _ocr_backend()
    log(f"🤖 [{scope_label}] 人机验证处理开始（OCR: {why}）")

    # 已经验证过
    try:
        if page.locator(".auth-captcha-box.verified").count() > 0:
            log(f"✅ [{scope_label}] 验证已通过（状态已是 verified）")
            return True
    except Exception:  # noqa: BLE001
        pass

    has_box = False
    try:
        page.wait_for_selector(".auth-captcha-box", state="visible", timeout=8000)
        has_box = True
    except Exception:  # noqa: BLE001
        has_box = False

    # ---------- 模式 1：自研点选题 ----------
    if has_box:
        for rnd in range(1, max_rounds + 1):
            try:
                if page.locator(".auth-captcha-box.verified").count() > 0:
                    log(f"✅ [{scope_label}] 验证通过")
                    return True

                challenge_shown = page.locator(".auth-captcha-challenge").count() > 0
                if not challenge_shown:
                    log(f"👉 [{scope_label}] 点击『I'm not a robot』复选框（第 {rnd} 轮）…")
                    try:
                        page.locator(".auth-captcha-inner").first.click(timeout=8000)
                    except Exception:  # noqa: BLE001
                        page.locator(".auth-captcha-box").first.click(timeout=8000)
                    page.wait_for_timeout(1800)
                    # 等 challenge 或 verified
                    for _ in range(20):
                        if page.locator(".auth-captcha-box.verified").count() > 0:
                            break
                        if page.locator(".auth-captcha-challenge").count() > 0:
                            break
                        page.wait_for_timeout(300)

                if page.locator(".auth-captcha-box.verified").count() > 0:
                    log(f"✅ [{scope_label}] 验证通过（无需选图）")
                    return True

                if page.locator(".auth-captcha-challenge").count() == 0:
                    log(f"⚠️ [{scope_label}] 第 {rnd} 轮未出现选图题目，继续等待…")
                    page.wait_for_timeout(1500)
                    continue

                target = safe_text(page.locator(".auth-captcha-challenge strong").first)
                log(f"📝 [{scope_label}] 目标文字: '{target}'")

                options = page.locator(".auth-captcha-option")
                n = min(options.count(), 8)
                if n == 0:
                    log(f"⚠️ [{scope_label}] 未找到选项按钮")
                    page.wait_for_timeout(1200)
                    continue

                if not ok:
                    log("❌ 无 OCR 能力，无法自动做题")
                    shot(page, f"captcha_no_ocr_{scope_label}")
                    return False

                best_idx, best_score, best_txt = -1, 0.0, ""
                scores = []
                for i in range(n):
                    btn = options.nth(i)
                    try:
                        img = btn.locator("img").first
                        src = img.get_attribute("src") or ""
                    except Exception:  # noqa: BLE001
                        src = ""
                    data = download_option_image(page, src)
                    if not data:
                        scores.append(0.0)
                        continue
                    best_for_opt, best_txt_for_opt = 0.0, ""
                    for cand in ocr_candidates(data):
                        sc = captcha_score(target, cand)
                        if sc > best_for_opt:
                            best_for_opt, best_txt_for_opt = sc, cand
                    log(f"   · 选项 {i + 1}: OCR='{best_txt_for_opt}' 相似度={best_for_opt:.2f}")
                    scores.append(best_for_opt)
                    if best_for_opt > best_score:
                        best_idx, best_score, best_txt = i, best_for_opt, best_txt_for_opt

                # 分数过低说明 OCR 全军覆没，宁可换题也别瞎点
                if best_idx < 0 or best_score < 0.55:
                    log(f"⚠️ [{scope_label}] 最高分仅 {best_score:.2f}，判定识别失败，换题")
                    shot(page, f"captcha_lowconf_{scope_label}_{rnd}")
                    try:
                        page.locator(".auth-captcha-retry").first.click(timeout=5000)
                    except Exception:  # noqa: BLE001
                        page.reload(wait_until="domcontentloaded")
                        page.wait_for_timeout(2500)
                    page.wait_for_timeout(1500)
                    continue

                log(f"🎯 [{scope_label}] 选择选项 {best_idx + 1}（'{best_txt}' vs '{target}'，{best_score:.2f}）")
                options.nth(best_idx).click(timeout=8000)
                page.wait_for_timeout(2500)

                # 结果判定
                for _ in range(24):
                    if page.locator(".auth-captcha-box.verified").count() > 0:
                        log(f"✅ [{scope_label}] 验证通过")
                        page.wait_for_timeout(800)
                        return True
                    if page.locator(".auth-captcha-hint").count() > 0:
                        break
                    page.wait_for_timeout(400)

                wrong = page.locator(".auth-captcha-hint").count() > 0
                if wrong:
                    log(f"⚠️ [{scope_label}] 选错了，换一道题重试")
                    shot(page, f"captcha_wrong_{scope_label}_{rnd}")
                    try:
                        page.locator(".auth-captcha-retry").first.click(timeout=5000)
                    except Exception:  # noqa: BLE001
                        page.reload(wait_until="domcontentloaded")
                        page.wait_for_timeout(2500)
                    page.wait_for_timeout(1500)
                    continue

                # 既没通过也没报错：再等一轮
                page.wait_for_timeout(1500)
            except Exception as e:  # noqa: BLE001
                log(f"⚠️ [{scope_label}] 第 {rnd} 轮异常: {e}")
                page.wait_for_timeout(1200)

        shot(page, f"captcha_failed_{scope_label}")
        log(f"❌ [{scope_label}] 人机验证未通过（已尝试 {max_rounds} 轮）")
        return False

    # ---------- 模式 2：cap-widget（Shadow DOM） ----------
    try:
        if page.locator("cap-widget").count() > 0:
            log(f"🤖 [{scope_label}] 检测到 cap-widget，尝试自动求解…")
            page.evaluate(
                """() => {
                    window.__capSolved = false;
                    document.querySelectorAll('cap-widget').forEach(w => {
                        w.addEventListener('solve', () => { window.__capSolved = true; });
                    });
                }"""
            )
            widget = page.locator("cap-widget").first
            for attempt in range(1, 4):
                try:
                    box = widget.bounding_box()
                    if box:
                        cx = box["x"] + min(24, box["width"] / 4)
                        cy = box["y"] + box["height"] / 2
                        page.mouse.move(cx - 40, cy - 20)
                        page.mouse.move(cx, cy, steps=5)
                        page.mouse.click(cx, cy)
                except Exception:  # noqa: BLE001
                    try:
                        widget.click(timeout=4000, force=True)
                    except Exception:  # noqa: BLE001
                        pass
                for _ in range(40):
                    solved = page.evaluate(
                        """() => {
                            if (window.__capSolved) return true;
                            const inp = document.querySelector('input[name="cap-token"]');
                            return !!(inp && inp.value && inp.value.length > 20);
                        }"""
                    )
                    if solved:
                        log(f"✅ [{scope_label}] cap-widget 验证通过")
                        return True
                    page.wait_for_timeout(500)
                log(f"⏳ [{scope_label}] cap-widget 第 {attempt} 次点击后仍在计算，继续等待…")
            shot(page, f"cap_widget_failed_{scope_label}")
            return False
    except Exception as e:  # noqa: BLE001
        log(f"ℹ️ [{scope_label}] cap-widget 检测异常: {e}")

    # ---------- 模式 3：没有验证 ----------
    log(f"ℹ️ [{scope_label}] 页面没有出现人机验证，按无需验证处理")
    return True


# ==================== 登录 ====================
def do_login(page) -> bool:
    log(f"\n================ 1. 登录 ================")
    log(f"🌐 打开登录页: {LOGIN_URL}")
    for attempt in range(1, 4):
        try:
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2500)
            if page.locator("#username").count() > 0:
                break
        except Exception as e:  # noqa: BLE001
            log(f"⚠️ 第 {attempt} 次打开登录页失败: {e}")
            page.wait_for_timeout(2000)
    else:
        shot(page, "login_page_failed")
        log("❌ 登录页打不开")
        return False

    shot(page, "01_login_page")
    log(f"🌐 当前页面标题: {safe_text(page.locator('h2, h1').first)}")

    page.locator("#username").first.wait_for(state="visible", timeout=15000)
    page.locator("#username").first.click()
    page.locator("#username").first.fill(ACCOUNT_USER)
    page.wait_for_timeout(400)
    page.locator("#password").first.click()
    page.locator("#password").first.fill(ACCOUNT_PASS)
    page.wait_for_timeout(400)

    captcha_ok = solve_captcha(page, "login")
    shot(page, "02_after_captcha")
    if not captcha_ok:
        log("❌ 登录人机验证未通过")
        return False

    # 点登录
    submit = wait_any(page, [
        "button.auth-submit-btn",
        ("role", "button|Sign in"),
        ("role", "button|Sign In"),
        "button[type='submit']",
    ], timeout_ms=12000)
    if submit is None:
        shot(page, "login_submit_missing")
        log("❌ 找不到登录按钮")
        return False

    try:
        submit.click()
    except Exception:  # noqa: BLE001
        page.locator("#password").first.press("Enter")
    log("👉 已提交登录表单，等待跳转…")

    # 等跳转
    for _ in range(60):
        page.wait_for_timeout(700)
        url = page.url
        if "/dashboard" in url or "/server/" in url:
            log(f"✅ 登录成功，已跳转: {url}")
            page.wait_for_timeout(2000)
            shot(page, "03_dashboard")
            return True
        if "/auth/verify-email" in url:
            log("❌ 账号需要邮箱验证，无法继续")
            shot(page, "login_email_verify")
            return False
        if "/auth/login/checkpoint" in url:
            log("❌ 账号开启了两步验证（2FA），需要人工处理")
            shot(page, "login_2fa")
            return False
        if "/auth/ip-suspended" in url:
            log("❌ 账号被判定 IP 共享而停用")
            shot(page, "login_ip_suspended")
            return False

    txt = body_text(page)
    shot(page, "login_failed")
    log(f"❌ 登录未跳转，页面提示: {txt[:300]}")
    return False


# ==================== Discord bots 列表 ====================
READ_BOTS_JS = """
() => {
  const rows = Array.from(document.querySelectorAll('li[data-testid="bot-row"]'));
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();

  // 单元格来源（见站点 BotsPage chunk）：
  //   <span class="cell"><span class="cellLabel">Plan</span> 值 </span>
  // 标签是 cell 的第一个「纯文本子元素」，值是紧随其后的文本节点或 badge 元素。
  // CSS Module 的 class 名被哈希过（HpList-module_xxx），所以按元素结构而不是按 class 名识别。
  const cellValue = (cell) => {
    if (!cell) return '';
    const label = cell.firstElementChild;
    if (label && !label.firstElementChild && norm(label.innerText).length <= 24) {
      const clone = cell.cloneNode(true);
      clone.removeChild(clone.firstElementChild);
      return norm(clone.innerText);
    }
    return norm(cell.innerText);
  };

  const out = [];
  rows.forEach((row, idx) => {
    const cells = Array.from(row.children || []);
    const link = row.querySelector('a[href^="/server/"]');
    const titleEl = link || row.querySelector('a');
    const name = norm(titleEl?.innerText || '');

    let status = cellValue(cells[2]);
    // 状态单元格里可能是 badge 元素，取它自己的文字更干净
    const badgeHost = cells[2];
    if (badgeHost) {
      const inner = Array.from(badgeHost.querySelectorAll('*')).filter(
        el => el.children.length === 0 && norm(el.innerText)
      );
      const cand = inner.length ? inner[inner.length - 1] : null;
      if (cand) status = norm(cand.innerText);
    }

    out.push({
      index: idx + 1,
      name,
      href: link ? link.getAttribute('href') : (titleEl?.getAttribute('href') || ''),
      sub: norm(row.querySelector('[class*="sub"]')?.innerText),
      plan: cellValue(cells[1]),
      status,
      renewal: cellValue(cells[3]),
      rowText: norm(row.innerText),
    });
  });
  return out;
}
"""


# bot 列表表头（7 种语言），用来剥掉解析结果里残留的列名前缀
COL_LABELS = {
    "plan": ["plan", "offre", "tarif", "plan(offer)", "oferta", "piano", "тариф"],
    "status": ["status", "statut", "estado", "stato", "zustand", "статус", "état", "state"],
    "renewal": ["renewal", "renouvellement", "renovación", "rinnovo", "verlängerung",
                "продление", "échéance", "echeance", "due date", "expiry"],
}


def strip_label(value: str, kind: str) -> str:
    """
    列表单元格的 innerText 会带上列名（如 'PlanFree' / 'StatusSuspended' / 'RenewalDecember 9, 2026'）。
    这里按已知列名把前缀去掉；剥完为空则原样返回。
    """
    v = (value or "").strip()
    if not v:
        return v
    low = v.lower()
    for lab in sorted(COL_LABELS.get(kind, []), key=len, reverse=True):
        if low.startswith(lab):
            rest = v[len(lab):].strip(" :：-—·|")
            if rest:
                return rest
            break
    return v


def clean_bots(bots: list) -> list:
    for b in bots:
        b["plan"] = strip_label(b.get("plan"), "plan")
        b["status"] = strip_label(b.get("status"), "status")
        b["renewal"] = strip_label(b.get("renewal"), "renewal")
    return bots


def read_bots(page) -> list:
    log(f"\n================ 2. 读取 Discord bots 列表 ================")
    log(f"🌐 打开: {BOTS_URL}")
    try:
        page.goto(BOTS_URL, wait_until="domcontentloaded", timeout=60000)
    except Exception as e:  # noqa: BLE001
        log(f"⚠️ 打开 bot 列表异常: {e}")
    page.wait_for_timeout(4000)

    if "/auth/login" in page.url:
        log("⚠️ 被踢回登录页，尝试从左侧菜单进入…")
        menu = wait_any(page, [
            ("role", "link|Discord bots"),
            ("role", "link|Bots Discord"),
            "a[href='/dashboard/bots']",
        ], timeout_ms=8000)
        if menu:
            menu.click()
            page.wait_for_timeout(4000)

    # 等表格出现
    for _ in range(25):
        try:
            if page.locator('[data-testid="bot-row"]').count() > 0:
                break
            if "no bot" in body_text(page).lower() or "aucun bot" in body_text(page).lower():
                break
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(600)

    shot(page, "04_bots_page")
    bots = []
    try:
        bots = clean_bots(page.evaluate(READ_BOTS_JS) or [])
    except Exception as e:  # noqa: BLE001
        log(f"⚠️ 解析 bot 行失败: {e}")

    if not bots:
        txt = body_text(page)
        log("⚠️ 页面上没有解析到 bot 行，页面文字片段：")
        log(txt[:600])
        # 兜底：整页文字里找 Suspended 行
    else:
        log(f"✅ 共发现 {len(bots)} 个 bot：")
        for b in bots:
            log(f"   [{b['index']}] {b['name']} | 计划={b['plan']} | 状态={b['status']} | 续期={b['renewal']} | {b['href']}")

    STATE["bots"] = bots
    return bots


def bot_needs_renew(bot: dict) -> bool:
    st = (bot.get("status") or "").lower()
    if not st:
        # 状态单元格拿不到时，用整行文本兜底
        st = (bot.get("rowText") or "").lower()
    return any(w in st for w in SUSPENDED_WORDS)


def bot_selected(bot: dict) -> bool:
    if not BOT_NAME_FILTER:
        return True
    name = (bot.get("name") or "").lower()
    return any(f in name for f in BOT_NAME_FILTER)


# ==================== 续期 ====================
def read_detail_info(page) -> dict:
    """从 bot 详情页尽量抓取结构化信息（状态 / 到期 / 续期日期）"""
    info = {}
    try:
        txt = body_text(page)
    except Exception:  # noqa: BLE001
        txt = ""
    info["page_text"] = txt
    # 常见字段标签
    labels = [
        ("status", ["Status", "Statut", "Estado", "Stato", "Статус"]),
        ("expires", ["Expires on", "Ends on", "Expire le", "Fin le", "Renewal", "Renouvellement", "Due date"]),
        ("plan", ["Plan", "Offre", "Tarif"]),
        ("memory", ["Memory", "RAM", "Mémoire"]),
        ("disk", ["Disk", "Storage", "Stockage"]),
    ]
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    for key, names in labels:
        for i, ln in enumerate(lines):
            for nm in names:
                if ln.lower().startswith(nm.lower()) or ln.lower() == nm.lower():
                    val = ln[len(nm):].strip(" :：-")
                    if not val and i + 1 < len(lines):
                        val = lines[i + 1].strip()
                    if val and key not in info:
                        info[key] = val
    return info


def find_renew_button(page):
    """在 bot 详情页找续期按钮（英文优先，多语言兜底）"""
    return wait_any(page, [
        ("role", "button|Renew for free"),
        ("text", "Renew for free"),
        "button:has-text('Renew for free')",
        ".cs-actions button.cs-primary:has-text('Renew')",
        ".hp-renew-action button",
        ("role", "button|Renew now"),
        "button:has-text('Renew now')",
        "button:has-text('Renewer')",
        "button:has-text('Renouveler')",
        "button:has-text('Renovar')",
        "button:has-text('Rinnova')",
        "button:has-text('Kostenlos')",
    ], timeout_ms=15000)


def renew_one(page, bot: dict) -> dict:
    """
    点 Manage 进详情 + 点 Renew for free + （必要时）过验证 + 回读结果
    """
    result = {
        "name": bot.get("name") or "?",
        "href": bot.get("href") or "",
        "plan": bot.get("plan") or "",
        "status_before": bot.get("status") or "",
        "renewal_before": bot.get("renewal") or "",
        "status_after": "",
        "renewal_after": "",
        "ok": False,
        "message": "",
    }

    target_url = urljoin(SITE_ORIGIN, bot.get("href") or "")
    log(f"\n================ 3. 处理 bot：{result['name']} ================")
    log(f"🌐 进入详情页: {target_url}")

    try:
        page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
    except Exception as e:  # noqa: BLE001
        log(f"⚠️ 直接打开详情页失败({e})，改为点 Manage 按钮")
        page.goto(BOTS_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        manage = wait_any(page, [
            f"a[href='{bot.get('href')}']",
            ("role", "link|Manage"),
            ("role", "button|Manage"),
        ], timeout_ms=10000)
        if manage is None:
            result["message"] = "找不到 Manage 入口"
            return result
        manage.click()
        page.wait_for_timeout(4000)

    page.wait_for_timeout(3500)
    shot(page, f"05_detail_{bot.get('index', 1)}")
    detail = read_detail_info(page)
    if detail.get("expires"):
        result["renewal_before"] = detail["expires"] or result["renewal_before"]
    # 详情页的字段名各页面不一致，抓不到就退回列表里的值，别打印一堆 "?"
    log(
        "ℹ️ 详情页信息: 状态={} 到期={} 计划={}".format(
            detail.get("status") or result["status_before"] or "未知",
            detail.get("expires") or result["renewal_before"] or "未知",
            detail.get("plan") or result["plan"] or "未知",
        )
    )

    btn = find_renew_button(page)
    if btn is None:
        shot(page, f"06_no_renew_btn_{bot.get('index', 1)}")
        txt = detail.get("page_text", "")
        snippet = ""
        for line in txt.splitlines():
            low = line.lower()
            if any(k in low for k in ("renew", "renouvel", "suspend", "disponible", "available")):
                snippet = line.strip()
                break
        result["message"] = f"详情页没有 Renew for free 按钮（{snippet or '无提示'}）"
        log(f"⚠️ {result['message']}")
        return result

    log(f"✅ 找到续期按钮: '{safe_text(btn)}'")

    if DRY_RUN:
        result["message"] = "DRY_RUN：已定位按钮但未点击"
        log(f"🧪 {result['message']}")
        return result

    try:
        btn.click()
        log("👉 已点击续期按钮")
    except Exception as e:  # noqa: BLE001
        log(f"⚠️ 点击失败({e})，尝试 JS 点击")
        try:
            btn.evaluate("el => el.click()")
        except Exception as e2:  # noqa: BLE001
            result["message"] = f"续期按钮点击失败: {e2}"
            return result

    page.wait_for_timeout(2500)
    shot(page, f"07_after_renew_click_{bot.get('index', 1)}")

    # 续期可能要求额外验证（弹窗里的 .auth-captcha-box，context=renewal_gate）
    try:
        if page.locator("div[role='dialog'] .auth-captcha-box, .auth-captcha-box").count() > 0:
            log("🤖 续期需要额外人机验证")
            if not solve_captcha(page, "renewal"):
                result["message"] = "续期人机验证未通过"
                log(f"❌ {result['message']}")
                return result
            page.wait_for_timeout(2000)
            shot(page, f"08_renew_captcha_done_{bot.get('index', 1)}")
    except Exception as e:  # noqa: BLE001
        log(f"ℹ️ 续期验证检测跳过: {e}")

    # ---------- 阶段 A：点击后先在详情页扫 60s，抓 toast / 报错 ----------
    ui_ok = False
    ui_msg = ""
    early_break = False
    for _ in range(75):
        page.wait_for_timeout(800)
        txt = body_text(page)
        low = txt.lower()

        if any(w in low for w in ("renewed, your bot is restarting", "renewed, your bot",
                                  "bot renewed", "renewal successful", "renewed successfully")):
            ui_ok = True
            ui_msg = "续期成功"
            break
        if any(w in low for w in ("too many attempts", "trop de tentatives")):
            ui_msg = "尝试次数过多，站点要求稍后再试"
            early_break = True
            break
        if any(w in low for w in ("session expired", "session expirée")):
            ui_msg = "会话已过期"
            early_break = True
            break
        if "renewal available in" in low or "renewal disponible" in low or "disponible dans" in low:
            for line in txt.splitlines():
                ll = line.lower()
                if "renewal available" in ll or "disponible dans" in ll:
                    ui_msg = line.strip()
                    break
            early_break = True
            break
        if "error while renewing" in low or "erreur lors du renouvellement" in low:
            ui_msg = "站点返回续期错误"
            early_break = True
            break
        if ui_msg:
            break

    shot(page, f"09_renew_result_{bot.get('index', 1)}")
    if early_break:
        result["ok"] = False
        result["message"] = ui_msg or "站点拒绝了本次续期"
        log(f"⚠️ {result['message']}")
        return result

    # ---------- 阶段 B：回 bot 列表用真实状态定论 ----------
    # 🔑 站点续期成功后 toast 只存活几秒，而且 bot 会被重新创建（状态短暂变 Created），
    #    所以「详情页有没有抓到文案」不可靠 —— 以列表里的 状态 / 续期日期 变化为准。
    before_need = bot_needs_renew(bot)
    renewal_changed = False
    try:
        page.goto(BOTS_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        for _ in range(12):
            rows = clean_bots(page.evaluate(READ_BOTS_JS) or [])
            if rows:
                break
            page.wait_for_timeout(1000)

        for r in rows:
            if (r.get("name") or "").strip().lower() == result["name"].strip().lower():
                result["status_after"] = (r.get("status") or "").strip()
                result["renewal_after"] = (r.get("renewal") or "").strip()
                break

        STATE["bots"] = rows or STATE["bots"]
        shot(page, f"10_bots_after_{bot.get('index', 1)}")

        if result["renewal_after"] and result["renewal_after"] != result["renewal_before"]:
            renewal_changed = True
        after_need = bot_needs_renew({"status": result["status_after"]})
    except Exception as e:  # noqa: BLE001
        log(f"⚠️ 回读 bot 列表失败: {e}")
        after_need = before_need
        rows = []

    ok = False
    if ui_ok:
        ok = True
        msg = "续期成功"
    elif renewal_changed and not after_need:
        ok = True
        msg = f"续期成功（续期日期已更新为 {result['renewal_after']}）"
    elif not after_need and result["status_after"] and before_need:
        ok = True
        msg = f"续期成功（状态变为 {result['status_after']}）"
    else:
        msg = ui_msg or (
            f"未确认成功：状态仍为 {result['status_after'] or '未知'}，"
            f"续期日期 {result['renewal_after'] or '未知'}"
        )

    result["ok"] = ok
    result["message"] = msg

    if result["status_after"]:
        log(f"ℹ️ 续期后：状态={result['status_after']} 续期={result['renewal_after']}")
    log(f"{'✅' if ok else '❌'} {result['message']}")
    return result


# ==================== 消息组装 ====================
def build_message() -> str:
    """组装纯文本消息（企业微信 text 类型，不含任何 markdown 语法）"""
    now = beijing_now_str()
    sep = "=" * 30
    lines = []
    lines.append("🎮 ACLClouds Discord Bot 续期报告")
    lines.append(sep)
    lines.append(f"账号：{ACCOUNT_USER or '未配置'}")
    lines.append(f"时间：{now}（北京时间）")

    ok_count = sum(1 for r in STATE["renewals"] if r.get("ok"))
    if STATE["renewals"]:
        lines.append(
            f"本次续期：成功 {ok_count} 个，未成功 {len(STATE['renewals']) - ok_count} 个"
        )

    lines.append("")
    lines.append(f"📋 Discord bots 列表（共 {len(STATE['bots'])} 个）")
    lines.append("-" * 30)
    if STATE["bots"]:
        for b in STATE["bots"]:
            flag = "🔴" if bot_needs_renew(b) else "🟢"
            lines.append(f"{flag} {b.get('name') or '?'}")
            lines.append(f"   计划：{b.get('plan') or '—'}")
            lines.append(f"   状态：{b.get('status') or '—'}")
            lines.append(f"   续期：{b.get('renewal') or '—'}")
            lines.append("")  # 每个 bot 之间留空行，便于超长时分条不拆散
    else:
        lines.append("未能读取到 bot 列表")

    if STATE["renewals"]:
        lines.append("")
        lines.append("🔁 续期执行结果")
        lines.append("-" * 30)
        for r in STATE["renewals"]:
            icon = "✅" if r.get("ok") else "❌"
            lines.append(f"{icon} {r['name']}")
            lines.append(f"   计划：{r.get('plan') or '—'}")
            lines.append(
                f"   状态：{r.get('status_before') or '—'} → {r.get('status_after') or '—'}"
            )
            lines.append(
                f"   续期时间：{r.get('renewal_before') or '—'} → "
                f"{r.get('renewal_after') or '—'}"
            )
            lines.append(f"   结果：{r.get('message') or '—'}")
            lines.append("")

    if STATE["notes"]:
        lines.append("")
        lines.append("ℹ️ 备注")
        lines.append("-" * 30)
        for n in STATE["notes"]:
            lines.append(f"· {n}")

    if STATE["errors"]:
        lines.append("")
        lines.append("⚠️ 异常")
        lines.append("-" * 30)
        for e in STATE["errors"]:
            lines.append(f"· {e}")

    lines.append("")
    lines.append(sep)
    lines.append(f"运行模式：{'DRY_RUN（未真正点击）' if DRY_RUN else '真实执行'}")

    # 收尾规整：连续空行压成一个空行，段尾不留空行（text 里多余空行很扎眼）
    out = []
    for ln in lines:
        if ln == "" and (not out or out[-1] == ""):
            continue
        out.append(ln)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


# ==================== 录屏 / 看门狗 ====================
def ensure_playwright_ffmpeg() -> bool:
    if not ENABLE_VIDEO:
        log("🎬 录屏开关为关闭")
        return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            _ = p.chromium.executable_path  # noqa: F841
    except Exception:  # noqa: BLE001
        pass
    try:
        import glob as _glob
        base = os.path.expanduser("~/Library/Caches/ms-playwright")
        cand = _glob.glob(os.path.join(base, "ffmpeg-*"))
        if os.name != "nt" and cand:
            return True
        out = subprocess.run([sys.executable, "-m", "playwright", "install", "ffmpeg"],
                             capture_output=True, text=True, timeout=240)
        if out.returncode == 0:
            return True
        log(f"⚠️ 安装 playwright ffmpeg 失败，关闭录屏: {out.stderr[-200:]}")
        return False
    except Exception as e:  # noqa: BLE001
        log(f"⚠️ ffmpeg 预检失败，关闭录屏: {e}")
        return False


def start_watchdog() -> threading.Timer:
    def _boom():
        log(f"⏰ 看门狗触发：运行超过 {WATCHDOG_SECONDS}s，强制中止")
        try:
            send_wechat(
                "⏰ ACLClouds 续期脚本超时\n"
                + "=" * 30 + "\n"
                f"运行超过 {WATCHDOG_SECONDS}s 仍无结果，已强制中止。\n"
                f"时间：{beijing_now_str()}（北京时间）"
            )
        except Exception:  # noqa: BLE001
            pass
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(3)

    t = threading.Timer(WATCHDOG_SECONDS, _boom)
    t.daemon = True
    t.start()
    return t


# ==================== 主流程 ====================
def main() -> None:
    log("=" * 74)
    log("ACLClouds · Discord Bots 自动续期（Camoufox / 英文界面）")
    log(f"时间：{beijing_now_str()}（北京时间）")
    log(f"登录页：{LOGIN_URL}")
    log(f"Bot 列表：{BOTS_URL}")
    log(f"浏览器语言：{CAMOUFOX_LOCALE}　伪装 OS：{CAMOUFOX_OS}　headless={HEADLESS}")
    log(f"DRY_RUN={DRY_RUN}　代理={PROXY_SERVER or '直连'}　录屏={ENABLE_VIDEO}")
    log("=" * 74)

    if not ACCOUNT_USER or not ACCOUNT_PASS:
        STATE["errors"].append("缺少 ACL_USERNAME / ACL_PASSWORD")
        send_wechat(build_message())
        die("缺少账号或密码环境变量")

    start_watchdog()

    if HEADLESS.lower() == "false":
        headless_opt = False
    elif HEADLESS.lower() == "true":
        headless_opt = True
    else:
        headless_opt = HEADLESS  # virtual / virtual-gpu

    launch_kwargs = {
        "headless": headless_opt,
        "humanize": True,
        "os": CAMOUFOX_OS,
        "locale": CAMOUFOX_LOCALE,
        "canvas_noise": True,
        "i_know_what_im_doing": True,
        "firefox_user_prefs": {
            # 浏览器 UI / 内置文案也锁英文
            "intl.locale.requested": CAMOUFOX_LOCALE,
            "intl.accept_languages": "en-US,en",
        },
    }
    if PROXY_SERVER:
        launch_kwargs["proxy"] = {"server": PROXY_SERVER}

    video_ok = ensure_playwright_ffmpeg()
    context_kwargs = {
        "viewport": {"width": 1600, "height": 1000},
        "locale": CAMOUFOX_LOCALE,
        "extra_http_headers": {"Accept-Language": "en-US,en;q=0.9"},
    }
    if video_ok:
        context_kwargs["record_video_dir"] = VIDEO_DIR
        context_kwargs["record_video_size"] = {"width": 1600, "height": 1000}

    page = None
    try:
        log(f"🚀 启动 Camoufox（headless={headless_opt}）…")
        with Camoufox(**launch_kwargs) as browser:
            context = browser.new_context(**context_kwargs)
            # 🔑 强制站点 UI 走英文（站点按 navigator.language 探测，localStorage 优先）
            context.add_init_script(
                "try { localStorage.setItem('selectedLanguage', 'en'); } catch (e) {}"
            )
            page = context.new_page()

            if not do_login(page):
                STATE["errors"].append("登录失败")
                return

            STATE["logged_in"] = True

            bots = read_bots(page)
            if not bots:
                STATE["notes"].append("未读取到 bot 列表（可能没有 bot 或页面结构变化）")

            todo = [b for b in bots if bot_selected(b) and bot_needs_renew(b)]
            skipped = [b for b in bots if not bot_needs_renew(b)]
            if skipped:
                STATE["notes"].append(
                    "状态正常（无需续期）：" + "、".join(b.get("name") or "?" for b in skipped)
                )

            if not todo:
                log("ℹ️ 没有状态为 Suspended 的 bot，无需续期")
                STATE["notes"].append("没有 Suspended 状态的 bot，本次未执行续期")
            else:
                log(f"🎯 需要续期的 bot：{', '.join(b.get('name') or '?' for b in todo)}")
                for bot in todo:
                    try:
                        res = renew_one(page, bot)
                    except Exception as e:  # noqa: BLE001
                        log(f"❌ 处理 {bot.get('name')} 异常: {e}")
                        log(traceback.format_exc())
                        res = {
                            "name": bot.get("name") or "?",
                            "plan": bot.get("plan") or "",
                            "status_before": bot.get("status") or "",
                            "renewal_before": bot.get("renewal") or "",
                            "status_after": "",
                            "renewal_after": "",
                            "ok": False,
                            "message": f"脚本异常: {e}",
                        }
                    STATE["renewals"].append(res)
                    if not res.get("ok"):
                        STATE["errors"].append(f"{res['name']}: {res.get('message')}")

    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        log(f"❌ 主流程异常: {e}")
        log(traceback.format_exc())
        STATE["errors"].append(f"主流程异常: {e}")
        try:
            if page is not None:
                shot(page, "99_fatal")
        except Exception:  # noqa: BLE001
            pass
    finally:
        msg = build_message()
        send_wechat(msg)
        # 控制台也留一份，便于看日志
        log("\n================ 推送内容 ================")
        log(msg)
        log("==========================================")
        # 落盘，Artifacts 里可以直接核对
        try:
            with open(os.path.join(SCREENSHOT_DIR, "wechat_message.txt"), "w", encoding="utf-8") as f:
                f.write(msg)
            with open(os.path.join(SCREENSHOT_DIR, "bots.json"), "w", encoding="utf-8") as f:
                json.dump({"bots": STATE["bots"], "renewals": STATE["renewals"]},
                          f, ensure_ascii=False, indent=2)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    # 把散落的视频文件挪进 videos/（catomfox 的 record_video 有时落在 cwd）
    try:
        for f in glob.glob("*.webm"):
            shutil.move(f, os.path.join(VIDEO_DIR, os.path.basename(f)))
    except Exception:  # noqa: BLE001
        pass
    main()
