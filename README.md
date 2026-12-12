# chat-archive · 本地 AI 对话归档检索工具

把 WorkBuddy / Codex / Claude Code 的本地会话，扫描成一个**可三层归档、可分类、可文件反查**的本地索引库，配 CLI + 本地网页。

解决什么问题：agent 对话越攒越多后，找回某次对话只能靠关键词全局搜，命中多了定位不到。本工具给每场对话建立**结构**（空间 → 主题 → 对话）和**蒸馏产物**（结论卡片），并提供**文件反向索引**。

## 界面

主界面：左栏空间/主题树 → 中间对话卡片 → 右栏结论卡片与涉及文件。

![主界面 · 档案馆](docs/screenshots/main.png)

常驻浮层：任意界面下 `⌃⌥K` 唤起，输入即搜，结果按消息级展示。

![常驻浮层 · 唤起即搜](docs/screenshots/overlay.png)

> 以上截图使用完全虚构的演示数据，仓库内不含任何真实对话记录。

## 下载 macOS 版

不想折腾环境：到 [Releases](https://github.com/2283011135/chat-archive/releases) 下载
`ChatArchive-0.1.0-macos-arm64.zip`，解压把 `ChatArchive.app` 拖进 `/Applications` 即可。

- 未签名，首次打开若被拦截：右键 → 打开，或 `xattr -dr com.apple.quarantine /Applications/ChatArchive.app`
- 需要本机有 Python 3.8+（`python3 --version` 能跑就行；没有则 `xcode-select --install` 或 `brew install python3`）
- 目前只出 Apple Silicon（arm64）包，Intel Mac 请走下面的源码方式
- 应用已自带 Python 后端与网页，不需要克隆仓库；索引库在 `~/Library/Application Support/chat-archive-shell/archive.db`

## 快速开始（源码）

```bash
git clone https://github.com/2283011135/chat-archive.git
cd chat-archive

# 1. 扫描（增量，约 1GB 数据几分钟；重复扫描按 mtime 秒过）
./chat-archive scan

# 2a. 启动本地网页
./chat-archive serve --open        # http://127.0.0.1:8765

# 2b. 启动 Electron 常驻浮层（见下方「Electron 浮层」）
cd shell && npm install && tools/build_app.sh   # 产出 build/ChatArchive.app
open build/ChatArchive.app                      # 打包态：双击亦可，⌃⌥K 唤起
# 开发态（源码直跑，改 main.js 后无需打包即生效）：
cd shell && npm start              # 托盘常驻，⌃⌥K 随时唤起浮层
```

> 只用 Python 3 标准库，无第三方依赖。`chat-archive` 可加入 PATH：
> `echo 'export PATH="$HOME/chat-archive:$PATH"' >> ~/.zshrc`

## 命令行

| 命令 | 说明 |
|---|---|
| `chat-archive scan [--full] [--source workbuddy,codex]` | 扫描建索引，`--full` 清空重建 |
| `chat-archive serve [--port 8765] [--open]` | 启动本地网页 |
| `chat-archive search 工单 退回` | 全文搜索 |
| `chat-archive search "file:OrderServiceImpl"` | 文件反查 |
| `chat-archive files OrderService` | CLI 文件反查（不带参数=高频文件榜） |
| `chat-archive show <id前缀>` | 看某场对话的详情卡片 |
| `chat-archive open <id前缀>` | **跳回原对话**：WorkBuddy 源唤起 `workbuddy://chat/<sessionId>` 深链；codex/claude 源无 URL scheme，改为拼终端恢复命令（`codex resume <sid>` / `claude --resume <sid>`，`cd <cwd> &&` 前缀）经 Terminal 唤起——索引库存了 session_id 与 cwd，命令可完整还原现场 |
| `chat-archive stats` | 索引库概览 |

## 检索语法（CLI 与网页通用）

- 多词 **AND**：`工单 退回`（中文自动切单字+二元组，英文按词）；AND 零命中时自动放宽为「任一命中」，界面会提示
- **拼音缩写**：`gd` / `gongdan` 都能找到「工单」（内置领域词典，一词多义时全部展开交给 OR 消歧）
- `file:类名或路径` —— 反查改动过该文件的所有对话
- `type:排查` —— 按类型过滤（排查/开发/运维/上线评估/文档）
- `tag:工单` —— 按标签过滤
- `space:my-web-app` —— 按空间过滤

网页与浮层的结果会**高亮命中词**；搜索默认走消息级（见「消息级搜索」），Tab 可切换会话级。

## 数据源（只读扫描，原文不出本机）

| 来源 | 路径 | 解析要点 |
|---|---|---|
| WorkBuddy | `~/.workbuddy/projects/*/​*.jsonl` | `ai-title` 取标题；`file-history-snapshot.trackedFileBackups` 取涉及文件 |
| Codex | `~/.codex/sessions/*/*/*/rollout-*.jsonl` | `session_meta` 取 cwd；`response_item` 取消息；工具调用参数提取路径 |
| Claude Code | `~/.claude/projects/*/​*.jsonl` | `message.content` + `tool_use.input` |

索引库：`data/archive.db`（SQLite + FTS5，中文单字+二元组分词）。

## 归档与打标规则

- **空间**：会话 cwd 的 basename（如 `my-web-app`）
- **主题**：关键词规则归并（工单与审批流 / 系统消息 / 登录与认证 / 权限与角色 / 数据与检索 / 部署与发布 / git 与网络 / 日志与监控 / 环境与工具链），无命中进「待归类」
- **类型**：排查 / 开发 / 运维 / 上线评估 / 文档，按关键词命中次数加权（标题权重加倍）
- **状态**：含「待确认/待验证/下一步/遗留」→ 待跟进；≤2 轮 → 进行中；其余 → 已解决
- **结论卡片**：从助手消息中正则提取「问题 / 根因 / 修复 / 验证」四段；抽不到退化为末条摘要。`card_source` 字段记录提取方式（rule / summary / none），后续可在此环节接入本地小模型

规则都在 `chat_archive/classify.py` 顶部，改完重扫即生效。

## 内容标题（回答「这场对话实际在讲什么」）

WorkBuddy 的 `ai-title` 是 AI 生成的标题，有时与消息方向偏差大（如整场在讲灰度发布，标题却是「运行日志查询脚本任务」）。每场对话额外蒸馏一个**内容标题**，且**一律当主角**——WorkBuddy 原名降级为卡片上的「原名」副标题（仍保留可查）。

**只读原则**：内容标题只写进本工具自己的索引库（`data/archive.db`），WorkBuddy/Codex/Claude 的源 jsonl 一律只读——全仓唯一的 `open(` 是读模式，唯一两类写操作是建索引库目录与写系统临时目录下的恢复脚本。工具从不改动任何 Agent 的自有标题。

提炼规则（三层兜底）：

1. **打分挑最优真实用户问句**——剥掉 agent 注入的系统上下文后，按「标题适配度」给所有候选问句打分（长度适中 +3、含领域词 +2、问句 +2、日志堆栈 −5、承接词开头 −1），取最高分；首问未必是主线（那场首问是「本地 admin 服务启动不起来」）
2. **摘要挖词**：任务型对话没有问句时，从上下文压缩摘要里挖高频领域二元组
3. **全文挖词**：兜底，剔除功能词二元组

剥离清单覆盖：`<system-reminder>` / `<user_query>` 只去标签留内容 / `previous_*` 历史回放 / `<cb_summary>`、`<conversation_history_summary>` 压缩摘要 / Codex 的 `# AGENTS.md instructions` 注入 / `# Context from my IDE setup` / `# Files mentioned by the user`（有 `## My request for Codex:` 时直接截到请求头）/ `@image#1:xxx.png`、`@docs/` 附件引用；URL 换成末段路径（`…/portal/order/reintroduce` → `reintroduce`，域名丢弃）；三段以上绝对路径压成末两段（URL 掩码不被啃）。

挖词结果**去重叠二元组**（指引·引指·植引 → 指引）、不足 10 字判为退化，此时回退原标题——原标题再弱也强于退化关键词。兜底摘要优先捞含「结论/因此/已修复」等标记的句子，比无脑取末条消息更接近结论（`card_source != rule` 的卡片在列表里挂「摘」徽标）。

## 消息级搜索（微信式）

除会话级卡片外，索引库还为**每一条消息**建了 FTS 全文索引（`msgs_fts`，同中文 n-gram 分词；系统上下文/历史回放不入索引）。搜索时默认展示**消息级结果**——像微信群里搜聊天记录那样，一行一条命中消息：

- 会话名（内容标题）+ 角色（🧑 我问 / 🤖 助手）+ **命中片段（关键词高亮、以第一个命中词为中心开窗）** + 时间
- 跨会话**轮询打散**：先取每场第一条命中、再第二条——不会让最新会话的几条刷满列表
- 点击行展开该消息的**上下文**（前后各 3 条，命中行高亮）；「打开会话 ↗」跳到该场详情，详情顶部展示「📍 你搜索的消息」上下文框（前后各 10 条，命中行绿底白字强高亮，自动滚动定位；消息超高时置顶展示）
- Tab 切换「💬 消息 / 🗃 会话」；消息结果支持 ↑↓ 移动、Enter 展开
- 多词 AND 零命中自动放宽 OR（提示「已放宽为任一命中」）；拼音缩写同样生效（`gd` → 工单）
- 浮层同样优先展示消息级结果，↵ 打开主界面并定位到该会话该消息（`?open=<id>&q=<词>&msg=<序号>`）

## Codex 续跑会话合并

Codex 续跑会把同一会话拆成多个 rollout 文件（每段只含新轮次）。扫描按 `session_meta.session_id` 分组合并：消息按文件名顺序拼接、文件取并集、工具数求和——否则「最后一段」会覆盖整场，**会话开场的真实提问（内容标题的唯一来源）随之丢失**。增量指纹 = 全段 mtime 之和，任一段变动即重新合并。

## 网页视图

1. **档案馆**：左栏三层树 → 中间卡片流（类型/状态/轮次/文件数/一句话结论）→ 右栏详情（结论卡片 + 涉及文件，点文件 chip 即反查）；搜索时结果区有「💬 消息 / 🗃 会话」双 Tab，消息 Tab 为微信式命中消息列表
2. **分类看板**：五列瀑布，一眼看清某段时间在干什么
3. **结论知识库**：所有对话的「问题→根因→修复」卡片池，全文检索
4. **数据源与命令**：扫描状态、命令速查、检索语法

交互：卡片复选框多选 → 底部批量条（批量星标/改分类/全选）；↑↓ 移动卡片焦点、Enter 开详情；详情面板 ⚡ 打开原对话（WorkBuddy 深链）/ ⌨️ 在终端恢复会话（codex/claude，自动 Terminal 唤起并回显命令）/ 📋 复制会话 ID 与原文路径 / ✏️ 人工编辑结论卡片（标记 `manual`，重扫不覆盖）；页面 30s 轮询索引库，有新对话自动刷新；空间树把 ≤1 场的时间戳名空间折叠进「📦 其他空间」。

## Electron 浮层（常驻桌面端）

`shell/` 是一个 Electron 壳：把已有的网页 UI 与 Python 后端包成桌面应用，核心体验是**任何界面下 ⌃⌥K 唤起的常驻浮层**（`⌃⌥K` 有意避开 IDEA 的 ⌘⇧K；占用冲突时回退 ⌃⇧K，也可用 `CHAT_ARCHIVE_HOTKEY=...` 环境变量覆盖）。

```
shell/
├── main.js            # 窗口/托盘/快捷键/sidecar 生命周期/自动扫描
├── sidecar.js         # 拉起 Python HTTP 服务（127.0.0.1:8791）、执行重扫
├── state.js           # userData 下的 JSON 状态（浮层位置、开关项）
├── preload.js         # 浮层渲染进程桥（contextBridge，最小能力面）
├── overlay/           # 浮层 UI（深色玻璃 launcher，自带搜索/键盘流）
├── assets/            # 图标（tools/make_icons.py 纯 Python 光栅化生成）
└── tools/
    ├── make_icons.py  # 生成 app/托盘图标
    └── build_app.sh   # 打包 ChatArchive.app
```

**打包成 macOS 应用（推荐日常使用）**

```bash
cd shell && tools/build_app.sh   # 产出 build/ChatArchive.app（约 234M）
open build/ChatArchive.app       # 双击亦可；托盘菜单支持开机启动
```

打包把 `main/preload/sidecar/overlay/assets` 注入 `Resources/app`，同时把 `chat_archive/`
与 `web/` 复制到 `Resources/`——sidecar 以 `__dirname/..` 为根，包内自带后端与网页，
产物不依赖本机仓库路径。打包态索引库写 `~/Library/Application Support/chat-archive-shell/archive.db`
（`.app` 包内不可写，且升级会覆盖整包）。源码改动后重新打包一次即可生效。

**架构**：Electron 只做窗口与进程管理；检索/分类/卡片全部逻辑仍在 `chat_archive`（Python sidecar，纯标准库）。主窗口直接加载 sidecar 的网页；浮层以 `file://` 加载、走 CORS 调同一套 API。选择此架构而非 Tauri：本机无 Rust 工具链，且可完整复用现有 Web 前端与 Python 后端。

**交互**
- 浮层：输入即搜（180ms 防抖，服务端 FTS；支持拼音缩写）→ 优先返回**消息级命中**（一行一条：会话名 + 高亮片段）→ ↑↓ 选择 → ↵ 打开（WorkBuddy 源会话唤起原对话深链；消息命中/其余源开主界面并定位到该会话该消息）→ ⌘S 星标当前选中 → Esc 隐藏；失焦自动隐藏（可关）；位置记忆
- **自动扫描**：浮层唤起或每 5 分钟检查一次索引新鲜度，超过阈值（默认 30 分钟，`CHAT_ARCHIVE_AUTOSCAN_MINUTES` 可覆盖）自动增量扫描（通常 <1s），完成后浮层自动刷新统计与结果；托盘/浮层均有开关
- 托盘：显示/隐藏浮层、打开主界面、重新扫描、失焦自动隐藏、自动扫描、开机启动、退出；点托盘图标切换浮层
- 主界面：与网页版一致；从浮层点「🖥 主界面」带 `?q=<当前搜索词>` 深链，主界面直接进入同一搜索结果
- 重扫由 sidecar 跑 `chat_archive scan`，跑完浮层 toast 提示并刷新统计

**启动与自愈**
- `cd shell && npm start`（首次 `npm install`；Electron 二进制走项目内 `.electron-cache` 缓存）
- Python 解释器探测顺序：`$CHAT_ARCHIVE_PYTHON` → PATH 的 `python3` → `/usr/bin/python3` → ServBay → Homebrew；解析结果写入状态文件，下次直接用
- 仓库根解析（.app 内）：`$CHAT_ARCHIVE_ROOT` → 开发态相对路径 → 打包时写入的绝对根 → 相对 .app 往上六级——项目整体搬迁也不用重新打包
- 端口固定 8791（与 `serve` 的 8765 隔离）；若被占用，后端自动顺延并通过 stdout 的 `CHAT_ARCHIVE_LISTENING` 行回传真实地址
- 关主窗口不退出（托盘常驻）； quit 走托盘「退出」或 ⌘Q

**已知边界**
- macOS 已验证；Windows/Linux 的托盘图标与深链需另行适配
- 在带文件沙箱的开发终端里启动需 `env -u ELECTRON_RUN_AS_NODE electron . --no-sandbox`（`npm run start:devbox`）——正常双击图标启动不受影响
- sidecar 若被杀（如系统清理），浮层显示「后端未连接」，重启应用即可

## 已知边界（MVP）

- 结论卡片是规则提取，依赖对话里出现「根因/修复」等标志语；纯问答型对话只有兜底摘要
- 文件路径从工具调用参数正则提取 + WorkBuddy 文件快照，可能漏（未在参数里显式出现的间接改动）
- 星标存储在索引库，未跟随原文
- 单文件解析失败只警告不中断；坏行跳过
- codex/claude 是终端 CLI、无 URL scheme，跳回原对话靠终端恢复命令（Terminal 唤起；唤起失败时页面回显命令供手动复制执行），体验上不等价于 WorkBuddy 深链

## 目录

```
chat-archive/
├── chat-archive          # 入口（bash）
├── chat_archive/         # Python 包（纯标准库）
│   ├── sources.py        # 三源发现与解析
│   ├── classify.py       # 打标规则
│   ├── cards.py          # 结论卡片提取
│   ├── store.py          # SQLite + FTS5（会话级 convos_fts + 消息级 msgs_fts）
│   ├── pinyin.py         # 拼音缩写 → 中文词（领域词典）
│   ├── server.py         # HTTP API + 静态页
│   ├── opener.py         # 跳回原对话：WorkBuddy 深链 / codex·claude 终端恢复
│   └── cli.py            # 命令行
├── shell/                # Electron 常驻浮层（见上）
├── web/index.html        # 网页 UI
├── docs/screenshots/     # 示例截图（虚构演示数据）
└── data/archive.db       # 索引库（scan 生成，不入库）
```

## 隐私

- 只读扫描本地会话文件，索引库落在 `data/archive.db`，原文不出本机；HTTP 服务只绑 `127.0.0.1`
- 仓库与安装包不含任何对话原文、索引库或运行截图；`.gitignore` 已排除 `data/`、`*.db`、构建产物
- 截图使用 `/tmp` 下临时生成、完全虚构的演示数据

## 许可证

[MIT](LICENSE)

