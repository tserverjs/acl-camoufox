# 🎮 acl-camoufox

基于 [Camoufox](https://camoufox.com)（开源、免费、无需 license key 的反检测 Firefox）实现的
**ACLClouds Discord Bot 自动登录 + 自动续期 + 企业微信通知**。

> 参考项目：[tserverjs/kata-camoufx](https://github.com/tserverjs/kata-camoufx)
> （同一套 Camoufox + GitHub Actions + 企微推送的思路，这里换成 ACLClouds 的站点结构）

---

## ✨ 它做什么

一句话：**登录 → 进 Discord bots → 挑出 Suspended 的 bot → 点 Manage → Renew for free → 结果推企微**。

完整链路：

1. 打开 `https://aclclouds.com/auth/login`，填用户名 / 密码
2. 通过站点自带的**图片点选人机验证**（本地 tesseract OCR 识别，选错自动换题重试）
3. 登录成功后进入左侧 **Servers → Discord bots**（`/dashboard/bots`）
4. 抓取列表全部 bot：**名称 / 计划 / 状态 / 续期日期**
5. 只要某行 `Status` 是 **Suspended**（含 fr/de/es/it/pt/ru 等价文案），就点该行 **Manage** 进详情页
6. 详情页点 **Renew for free** 完成免费续期（若弹出续期专用验证弹窗，同样自动 OCR 通过）
7. 续期后回读该 bot 的**最新状态 + 新的续期时间**
8. 把 **bot 信息 + 续期时间 + 执行结果** 用 Markdown 推送到**企业微信机器人**

---

## 🖥️ 浏览器语言强制英文

Camoufox 的 `locale=` 只管 `navigator.language` / `Intl` / `Accept-Language`，
而 ACLClouds 的 UI 语言是**按 `navigator.language` 探测、localStorage 优先**的（见站点
`PublicLanguageContext` chunk：`localStorage.selectedLanguage → user.language → navigator.languages → "fr"`）。
所以脚本做了三层锁定：

```python
launch_kwargs = {
    "locale": "en-US",                       # navigator.language / Intl / Accept-Language
    "firefox_user_prefs": {
        "intl.locale.requested": "en-US",    # 浏览器 UI 语言（Gecko 启动期 pref）
        "intl.accept_languages": "en-US,en", # HTTP Accept-Language
    },
}
# 站点 UI 语言：进入页面第一时间写入 localStorage
context.add_init_script("try { localStorage.setItem('selectedLanguage', 'en'); } catch (e) {}")
```

这样页面里看到的按钮就是 `Manage` / `Renew for free` / `Suspended`，脚本按英文文案定位；
万一站点语言被服务端改成别的，匹配规则里也带了 7 种语言的兜底文案。

---

## 🤖 人机验证怎么过的

ACLClouds 用的是自研「点选题」（不是 Turnstile，也不是 reCAPTCHA）：

| 环节 | 站点实现 | 脚本做法 |
| :--- | :--- | :--- |
| 拿题 | `GET /auth/captcha/challenge?context=login` | 页面自动请求，脚本只读 DOM |
| 题干 | `.auth-captcha-challenge strong`（如 `Cloud`） | 直接读文本 |
| 选项 | `.auth-captcha-option > img`（`/auth/captcha/image?t=...`，200×46 PNG） | 用浏览器上下文下载图片 |
| 识别 | 深色粗体英文单词 + 彩色干扰点 | RGB 阈值去噪 → 4 倍放大 → tesseract（3 组 PSM 取最长结果） |
| 选择 | 点对应按钮 | 文本相似度（difflib + 包含关系）选最高分 |
| 失败 | `.auth-captcha-hint` 出现「Wrong choice」 | 自动点 `.auth-captcha-retry` 换题，最多 12 轮 |

另外还兼容两种兜底实现：`cap-widget`（Shadow DOM 复选框 + PoW）与「无验证」模式。

---

## 📁 目录结构

```text
.
├── acl_camoufox.py                  # 主脚本（登录 + 抓取 + 续期 + 企微推送）
├── requirements.txt                 # Python 依赖
├── .github/workflows/
│   └── acl-camoufox.yml             # GitHub Actions 工作流（每日定时 + 手动触发）
├── screenshots/                     # 关键节点截图 / 企微消息原文 / bots.json（运行时生成）
├── videos/                          # 操作录屏 .webm（运行时生成）
└── README.md
```

---

## 🚀 GitHub Actions 使用（推荐）

### 1. 配置 Secrets

仓库 → **Settings → Secrets and variables → Actions → New repository secret**

| 名称 | 必填 | 说明 |
| :--- | :---: | :--- |
| `ACL_USERNAME` | ✅ | ACLClouds 账号（邮箱或用户名） |
| `ACL_PASSWORD` | ✅ | ACLClouds 密码 |
| `WECHAT_WEBHOOK_KEY` | ⭕ | 企业微信机器人 key（群机器人 Webhook 里 `key=` 后面那段） |

### 2. 可选 Variables

仓库 → **Settings → Secrets and variables → Actions → Variables**

| 名称 | 默认 | 说明 |
| :--- | :--- | :--- |
| `BOT_NAME_FILTER` | 空 | 只处理名称包含该子串的 bot，如 `jjboom` |
| `ENABLE_VIDEO` | `true` | 是否录屏（关掉可省 Artifacts 体积与时间） |
| `ACL_LOGIN_URL` | `https://aclclouds.com/auth/login` | 登录地址 |
| `ACL_BOTS_URL` | `https://aclclouds.com/dashboard/bots` | bot 列表地址 |

### 3. 运行

- **自动**：每天 UTC 02:00（北京时间 10:00）跑一次
- **手动**：Actions → 🎮 ACLClouds Discord Bot 自动续期 → **Run workflow**
  - `dry_run=true`：只走流程到「找到 Renew for free 按钮」为止，**不真点**，适合先验证选择器
  - `bot_filter=jjboom`：这次只处理这一个 bot

跑完在 Artifacts 里能拿到：截图、`wechat_message.md`（推送原文）、`bots.json`（结构化抓取结果）、录屏。

---

## 💻 本地运行

```bash
python3.12 -m venv .venv && source .venv/bin/activate

pip install --pre "camoufox[geoip]" requests pillow pytesseract
python -m camoufox fetch          # 下载隐身 Firefox 内核
python -m playwright install ffmpeg   # 可选，录屏用

# Linux 还要装 OCR
sudo apt-get install -y tesseract-ocr tesseract-ocr-eng
# macOS
brew install tesseract
```

```bash
export ACL_USERNAME='you@example.com'
export ACL_PASSWORD='your-password'
export WECHAT_WEBHOOK_KEY='xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx'   # 可留空
export HEADLESS=false      # 本地想看到浏览器就设 false；服务器用 virtual
export ENABLE_VIDEO=false  # 本地不想录屏就关掉

python acl_camoufox.py
```

首跑建议先 `export DRY_RUN=true`，确认能正确登录、抓到 bot 列表、定位到续期按钮，再放开真续期。

---

## ⚙️ 全部环境变量

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `ACL_USERNAME` | — | **必填**，账号 |
| `ACL_PASSWORD` | — | **必填**，密码 |
| `WECHAT_WEBHOOK_KEY` | 空 | 企业微信机器人 key；空则只打印不推送 |
| `ACL_LOGIN_URL` | `https://aclclouds.com/auth/login` | 登录页 |
| `ACL_BOTS_URL` | `https://aclclouds.com/dashboard/bots` | bot 列表页 |
| `BOT_NAME_FILTER` | 空 | 逗号分隔的名称过滤，空=全部 |
| `DRY_RUN` | `false` | `true` 时定位到按钮但不点击 |
| `PROXY_SERVER` | 空 | 如 `socks5://127.0.0.1:40000` |
| `HEADLESS` | `virtual` | `virtual`（自带虚拟显示，最稳）/ `true` / `false` |
| `CAMOUFOX_OS` | `windows` | 伪装 OS 指纹：`windows` / `macos` / `linux` |
| `ENABLE_VIDEO` | `true` | 是否录屏 |
| `WATCHDOG_SECONDS` | `900` | 硬超时，超时强制中止并推企微告警 |

---

## 📨 企微消息长什么样

```markdown
## 🎮 ACLClouds Discord Bot 续期报告
> 账号：**you@example.com**
> 时间：2026-12-09 23:50:00（北京时间）
> 本次续期：<font color="info">1 成功</font> / <font color="warning">0 未成功</font>

### 📋 Discord bots 列表
- 🔴 **jjboom**｜Python 3.11 Free｜状态 `Suspended`｜续期 `December 9, 2026`
- 🟢 **other-bot**｜Node.js 20 Free｜状态 `Active`｜续期 `December 20, 2026`

### 🔁 续期执行结果
✅ **jjboom**
　· 计划：Python 3.11 Free
　· 状态：`Suspended` → `Active`
　· 续期时间：December 9, 2026 → **December 13, 2026**
　· 结果：续期成功
```

---

## 🧯 常见问题

**Q：日志里出现「详情页没有 Renew for free 按钮」**
说明这个 bot 当前还不能续期。ACLClouds 免费版的续期窗口是**到期前 2 天**才打开，
页面会显示 `Renewal will be available 2 days before expiration` / `Renewal available in N day(s)`，
脚本会把这句话带回企微。等窗口打开后再跑即可。

**Q：一直选错验证码**
本地检查 `tesseract --version` 是否可用；OCR 对彩色干扰点很敏感，脚本已做 RGB 阈值去噪 + 4 倍放大，
必要时把 `ocr_image_bytes` 里的阈值 `120` 调大（例如 `150`）以保留更细的字形。

**Q：想只盯一个 bot**
仓库 Variables 里设 `BOT_NAME_FILTER=jjboom`，或手动触发时填 `bot_filter`。

**Q：被 2FA / 邮箱验证挡住了**
脚本会明确报 `账号开启了两步验证（2FA），需要人工处理` 或 `账号需要邮箱验证`，这两种情况无法自动过。

---

## ⚖️ 免责声明

本项目仅用于**自动化你自己账号下已有的合法续期操作**，不绕过任何付费流程、不做批量注册或风控对抗。
请遵守 ACLClouds 的服务条款；因使用本脚本造成的账号风险由使用者自行承担。

## 📄 License

MIT
