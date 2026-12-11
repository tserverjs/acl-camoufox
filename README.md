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

ACLClouds 用的是自研「点选题」（不是 Turnstile，也不是 reCAPTCHA）。实测同一次会话里
**两种形态都会出现**，脚本按顺序自适应：

| 形态 | DOM 特征 | 脚本做法 |
| :--- | :--- | :--- |
| **点选题**（主） | `.auth-captcha-box` + `.auth-captcha-challenge strong`（题干，如 `VPS`）+ `.auth-captcha-option > img` | 下载选项图 → 多阈值去噪 + 4× 放大 → tesseract 多 PSM → 词库吸附打分 → 点最高分 |
| **cap-widget**（备） | `<cap-widget>` 自定义元素 + Shadow DOM 复选框 + PoW 计算 | 鼠标模拟真人点复选框，轮询 `input[name="cap-token"]` 是否注入 |
| **无验证** | 两者都不存在 | 直接放行 |

点选题的关键是打分逻辑——tesseract 容易把 `Serveur` 认成 `Seweur`、`Panel` 认成 `Pane1`，
所以除了原始字符串相似度，还会把 OCR 结果**吸附到站点固定词库**（`CAPTCHA_VOCAB`，
直接从真实 challenge 响应里抓出来的词：`ACLClouds / Panel / Discord / Serveur / VPS / Bot / Minecraft …`）
再比对一次，取两者较高分。本地实测 5/5 通过，最高分低于 `0.55` 时宁可换题也不瞎点。

---

## ✅ 实测记录（非 DRY_RUN，真实续期）

在真实账号上跑通过的完整链路：

```text
✅ [login] cap-widget 验证通过
✅ 登录成功，已跳转: https://aclclouds.com/dashboard
✅ 共发现 1 个 bot：
   [1] jjboom | 计划=Free | 状态=Suspended | 续期=December 9, 2026 | /server/15d5a61a-...
🎯 需要续期的 bot：jjboom
✅ 找到续期按钮: 'Renew for free'
👉 已点击续期按钮
ℹ️ 续期后：状态=Created 续期=December 13, 2026
✅ 企业微信推送成功
```

推送出去的消息（`text` 纯文本）：

```text
📋 Discord bots 列表（共 1 个）
------------------------------
🟢 jjboom
   计划：Free
   状态：Created
   续期：December 13, 2026

🔁 续期执行结果
------------------------------
✅ jjboom
   计划：Free
   状态：Suspended → Created
   续期时间：December 9, 2026 → December 13, 2026
   结果：续期成功（续期日期已更新为 December 13, 2026）
```

> ⚠️ 一个实测踩到的坑：站点续期成功后 **toast 只存活几秒**，而且 bot 会被重新创建，
> 状态会短暂变成 `Created`（随后才回到 `running`）。
> 所以**不能用「有没有抓到成功文案」判断成败**，脚本改成以 bot 列表里的
> **状态变化 + 续期日期变化** 为准（`renew_one` 阶段 B）。

---

## 📁 目录结构

```text
.
├── acl_camoufox.py                  # 主脚本（登录 + 抓取 + 续期 + 企微推送）
├── setup_secrets.py                 # 一键写入 Actions Secrets（libsodium 加密）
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

也可以命令行一把梭，不用点网页：

```bash
pip install pynacl requests
export GITHUB_TOKEN=ghp_xxx          # 需 repo 权限
export ACL_USERNAME='you@example.com'
export ACL_PASSWORD='your-password'
export WECHAT_WEBHOOK_KEY='xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx'
python setup_secrets.py              # 默认写 tserverjs/acl-camoufox
```

> GitHub Secrets 是只写不可读的，没法从别的仓库 copy 过来，所以要么手动填，要么用上面的脚本。

### 2. 可选 Variables

仓库 → **Settings → Secrets and variables → Actions → Variables**

| 名称 | 默认 | 说明 |
| :--- | :--- | :--- |
| `BOT_NAME_FILTER` | 空 | 只处理名称包含该子串的 bot，如 `jjboom` |
| `ENABLE_VIDEO` | `true` | 是否录屏（关掉可省 Artifacts 体积与时间） |
| `ACL_LOGIN_URL` | `https://aclclouds.com/auth/login` | 登录地址 |
| `ACL_BOTS_URL` | `https://aclclouds.com/dashboard/bots` | bot 列表地址 |

### 3. 运行

- **自动**：GitHub 原生 `schedule` 兜底（北京时间 10:00 / 18:00 / 23:00 三个点）
- **手动**：Actions → 🎮 ACLClouds Discord Bot 自动续期 → **Run workflow**
  - `dry_run=true`：只走流程到「找到 Renew for free 按钮」为止，**不真点**，适合先验证选择器
  - `bot_filter=jjboom`：这次只处理这一个 bot

跑完在 Artifacts 里能拿到：截图、`wechat_message.txt`（推送原文）、`bots.json`（结构化抓取结果）、录屏。

---

## ⏰ 定时触发（重要：为什么不能只靠 GitHub 自带 schedule）

### 问题

**GitHub Actions 的 `schedule` 在个人低活跃仓库上不可靠**，会延迟、漂移、甚至整次跳过。
本项目的实测证据：

| 仓库 | 配置的 cron | 实际触发时间 |
| :--- | :--- | :--- |
| kata-camoufx | `0 2 * * *`（UTC 02:00） | 12-06 `09:46` / 12-07 `10:52` / 12-08 `12:43` / 12-09 `14:06`（全 UTC） |
| acl-camoufox | `0 10 * * *` | **一次都没有触发过**（只有 push / workflow_dispatch） |

延迟不是几分钟，而是 **7~12 小时且逐日推后**；`acl-camoufox` 建库后三天内 `schedule` 事件数为 0。
另外 GitHub 官方明确：仓库连续 **60 天无提交**会自动禁用定时工作流。

### 解决方案：外部定时器调 `workflow_dispatch`

GitHub 的 `workflow_dispatch` REST 接口是**即时、可靠**的，用外部 cron 每天调一次即可。
本项目提供 `trigger_workflows.py` 做这件事。

#### 方式 A：自己的服务器 crontab（最稳）

```bash
pip install requests
export GITHUB_TOKEN=ghp_xxx          # 需 repo 权限

# 先试跑，确认两个仓库都能触发
python trigger_workflows.py

# 写进 crontab（每天 UTC 10:00 = 北京 18:00）
crontab -e
0 10 * * * /usr/bin/python3 /path/to/trigger_workflows.py >> /var/log/acl-trigger.log 2>&1
```

常用参数：

```bash
python trigger_workflows.py --only acl       # 只触发 acl-camoufox
python trigger_workflows.py --only kata      # 只触发 kata-camoufx
python trigger_workflows.py --dry-run        # 只打印请求，不真发
```

#### 方式 B：免费在线 cron 服务（不用自己的服务器）

以 **cron-job.org** 为例，建一个 job：

| 字段 | 值 |
| :--- | :--- |
| URL | `https://api.github.com/repos/tserverjs/acl-camoufox/actions/workflows/acl-camoufox.yml/dispatches` |
| Method | `POST` |
| Schedule | 每天 10:00（注意选 UTC 或对应你的时区） |
| Headers | `Authorization: Bearer ghp_xxx`<br>`Accept: application/vnd.github+json`<br>`Content-Type: application/json` |
| Body | `{"ref":"main"}` |

`kata-camoufx` 同理，把 URL 换成：

```
https://api.github.com/repos/tserverjs/kata-camoufx/actions/workflows/katabump-renew.yml/dispatches
```

要传参就在 Body 里加 `inputs`（**参数名必须已在 workflow 的 `workflow_dispatch.inputs` 声明**，
否则 GitHub 会返回 `422 Unexpected inputs provided`）：

```json
{"ref":"main","inputs":{"dry_run":"true"}}
```

> 用 curl 手动验证（返回 `204 No Content` 即为成功）：
>
> ```bash
> curl -i -X POST \
>   -H "Authorization: Bearer $GITHUB_TOKEN" \
>   -H "Accept: application/vnd.github+json" \
>   https://api.github.com/repos/tserverjs/acl-camoufox/actions/workflows/acl-camoufox.yml/dispatches \
>   -d '{"ref":"main"}'
> ```

### 相关坑（已修）

- **inputs 被删导致 422**：在 GitHub 网页上编辑 workflow 时，`workflow_dispatch.inputs` 整段被删掉，
  但 `run` 步骤仍在引用 `github.event.inputs.dry_run`，于是带参触发直接 422。现已恢复 inputs 声明。
- **cron 注释与实际值不符**：kata-camoufx 曾出现注释写「UTC 02:00 / 北京 10:00」而实际值是
  `0 11 * * *`（UTC 11:00 / 北京 19:00），已修正。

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

推送使用企业微信机器人的 **`text` 纯文本** 类型（不是 markdown，没有 `**` / `<font>` / 反引号），
在手机和桌面端都能原样显示：

```text
🎮 ACLClouds Discord Bot 续期报告
==============================
账号：you@example.com
时间：2026-12-10 00:27:09（北京时间）
本次续期：成功 1 个，未成功 0 个

📋 Discord bots 列表（共 2 个）
------------------------------
🔴 jjboom
   计划：Python 3.11 Free
   状态：Suspended
   续期：December 9, 2026

🟢 other-bot
   计划：Node.js 20 Free
   状态：Active
   续期：December 20, 2026

🔁 续期执行结果
------------------------------
✅ jjboom
   计划：Python 3.11 Free
   状态：Suspended → Created
   续期时间：December 9, 2026 → December 13, 2026
   结果：续期成功（续期日期已更新为 December 13, 2026）

==============================
运行模式：真实执行
```

> `text` 类型单条上限 **2048 字节**（UTF-8，中文约 3 字节/字）。
> bot 多、内容超长时脚本会**按空行块边界自动拆成多条**依次发送（每条 ≤1800 字节），
> 尽量不把一个 bot 的信息拆到两条消息里；日志里会打印实际拆了几条。

---

## 🧯 常见问题

**Q：`python -m camoufox fetch` 报 `403 rate limit exceeded`**
这是 camoufox 去 GitHub API 查 release 被限流（和脚本无关，公共 IP 上很常见）。
工作流里已经给这一步注入了 `GITHUB_TOKEN` 并带 5 次重试，正常不会再犯；
本地跑可以 `export GITHUB_TOKEN=ghp_xxx` 后重试。

**Q：为什么把 camoufox 钉在 `==0.5.9`？**
从 0.5.10b0 起 camoufox 把内核部分拆成了独立的 `camoucore` 包，行为有变动。
本项目是在 0.5.9 上端到端验证通过的，所以钉住以免上游发新版把流程跑挂。
想升级就先手动跑一次 `DRY_RUN=true` 确认。

**Q：日志里出现「详情页没有 Renew for free 按钮」**
说明这个 bot 当前还不能续期。ACLClouds 免费版的续期窗口是**到期前 2 天**才打开，
页面会显示 `Renewal will be available 2 days before expiration` / `Renewal available in N day(s)`，
脚本会把这句话带回企微。等窗口打开后再跑即可。

**Q：一直选错验证码**
本地检查 `tesseract --version` 是否可用；OCR 对彩色干扰点很敏感，脚本已做 RGB 阈值去噪 + 4 倍放大，
必要时把 `_THRESHOLDS` 里的阈值往小调（例如加 `85`）以保留更细的字形，或往 `CAPTCHA_VOCAB` 里补词。

**Q：状态显示 Created 而不是 running**
`Created` 是 bot 被重新创建后的瞬态，站点会自行推进到 `running`。续期判成败看的是
**续期日期有没有往后跳**，`Created` 本身不算异常，也不会被判定成 Suspended 而重复续期。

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
