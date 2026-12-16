# 团团 AI 公开版使用说明

## 有历史记录时怎么选

**批量数据库导入**适合已经有完整数据库快照的人。在桌面端点「从微信读取 → 批量导入 → 选择数据库」。可多选同一账号的记录库及匹配的联系人库。常规浏览器页面只支持导出文件和粘贴原文。

1. 只选自己持有的完整本机快照。不要移动、修改正在使用的微信文件，也不要删除日志。文件存在尚未合并的写入日志时会停止，避免漏读近期消息。
2. 需要口令时会出现一个系统原生输入框。该框只接受用户已有的兼容数据库口令，不应填写微信登录密码。多选的加密快照须使用相同口令。团团不会自动寻找、猜测或获取口令。
3. 带有发送方向的数据会自动检查本人身份。没有方向标记的数据会请你输入快照内的本人账号标识。所属账号不确定时请取消。
4. 预览显示原始消息数、会话数、可用名称和日期范围。多份重复快照的总数可能高于最终入库数。预览在 3 分钟后过期。点击确认前不会写入消息。
5. 如需持续补齐，可勾选「记住本次来源」。这会替换上次保存的数据库连接。未勾选时只导入一次，并保留之前已启用的连接。电脑没有其他程序更新快照时，团团无法看到微信中的新内容。

数据库以只读方式打开，整批消息、账号和进度在同一事务里提交。核对期间可点「取消导入」撤销本批。进度包含原样跳过的记录，最后保存阶段不能取消。账号冲突、检测到文件变化或中途取消会回滚本批。变化文件会重新扫描，按内容分块比较，避免重复解析未变化的消息。归档库不会因为源文件里一条消息消失而自动删除本机历史。

### 从另一份团团历史迁移

已有团团历史时，可在原桌宠「设置 → 同步 → 迁移到另一台电脑」中选择「导出团团历史包」。在新桌宠点「从微信读取 → 批量导入 → 选择聊天文件」，选择该 `.tuantuan` 历史包并核对消息总数。两份应用可以在同一台电脑上分别保留自己的资料目录。历史包没有加密，请妥善保管。

迁移不会启用实时链接。之后需要补齐时，重新导出更新的历史包再导入，或在使用时选择只存同一账号导出文件的同步目录。相同的消息编号会在同一会话内去重。

## 兼容范围

**每次最多 64 个数据库文件**，支持扩展名 `.db`、`.db3`、`.sqlite`、`.sqlite3` 和 `.sqlcipher`。文件需要能够以普通 SQLite 或本项目 SQLCipher 驱动的标准参数只读打开。不能保证个人微信任意版本的加密文件可直接打开，也不支持把整份官方备份目录当成聊天数据库。

- 通用表名为 `messages`。需要 `time`、`content`、`message_id`、`sender_id`、`conversation_id`、`is_sender`。建议另带 `sender`、`conversation`、`type`、`conversation_type` 和 `transcript`。缺少稳定身份或方向时，优先补全来源文件。
- 另支持从可读的微信 4.x 风格快照解析会话分表、发言人映射和配套的联系人备注。实现基于虚构表结构测试，不能覆盖所有微信版本。没有自己账号标识时，请使用带有明确本人标记的导出。
- 时间接受常见 ISO 日期时间或 Unix 秒、毫秒。媒体消息只保留类型或已有转写，未提取语音、图片和视频原件。
- 组合键 `conversation_id` 与 `message_id` 用于定位已有记录。请确保不同来源的编号规则一致。

**已有文件导入**支持一次选择多个文件，每份最大 512 MB。选择同步目录时只读取该目录第一层，请勿选下载目录、项目根目录或混有其他账号的文件夹。

- CSV 参考 [虚构示例](../data/example.csv)。推荐保留稳定的会话、消息、发送者标识和发送方向。
- JSON 支持事件数组，JSONL/NDJSON 每行一个对象。`role` 的 `user` 表示本人，`persona` 表示对方，`system` 表示系统消息。
- `.tuantuan` 是用「设置 → 同步 → 迁移到另一台电脑」导出的压缩历史包。包含聊天、联系人标识和已有转写，不包含附件原件、服务设置或口令。

```json
{"id":"demo-001","occurredAt":"2025-01-10 09:30:00","role":"user","sender":"我","senderId":"demo-self","conversation":"徒步小组","conversationId":"demo-group","conversationType":"group","type":"text","text":"我带两瓶水"}
```

**当前聊天**适合临时整理一小段原文。在微信打开一个会话，点「当前聊天 → 读取当前聊天原文」。仅在客户端通过 Windows UI Automation 或 macOS 辅助功能公开了可识别的消息列表时可用。macOS 未授权时请在系统设置里检查「隐私与安全性 → 辅助功能」。无法提供原文时可以在微信选择消息复制，再粘贴到文本框。团团不会后台监听剪贴板或截图。

文字缺少准确时间或发言人时请手动核实。群聊中同名成员需要自己区分。手动新建的同名会话默认独立，补录时请在整理前选中「已有会话」。这类记录没有微信原始消息编号，会按同一会话内的时间、发言人、正文及重复次数近似去重，务必核对相同时间的短句。

## 数据存在哪里

| 运行方式 | 本机资料目录 |
| --- | --- |
| Windows 安装版 | `%LOCALAPPDATA%\TuantuanPublic` |
| Windows 源码启动 | 项目根目录 |
| macOS | `~/Library/Application Support/TuantuanPublic` |

`data/history` 保存 SQLite 历史库和可选来源设置，`data/history-imports` 保存导入的文件副本。`data/ai` 保存经过系统保护的 AI 服务设置。`output` 可能包含个人分析和操作结果。以上目录均不应发布。关闭自动补齐或删除连接不会删除已导入记录。卸载前请自行核对需要保留的内容。

**默认以一个系统用户的一份资料目录对应一个微信账号**。没有可靠本人标识的旧导出不能自动核对其所属账号，混用时请分开保存。账号有冲突时程序将跳过或停止导入。无需把数据库口令、AI Key 或微信号发给维护者。

## 本地构建和验证

Windows 使用 64 位 Python 3.12、Inno Setup 6 和 PyInstaller。在安装桌面依赖后执行以下命令。

```powershell
python -m pip install pyinstaller pytest
python tools/update_pet_assets.py --check
python -m pytest -q
python tools/check_history_runtime.py
node --test tests/test_reader_core.cjs tests/test_frontend_state.cjs tests/test_pet_state.cjs
.\packaging\build_release.ps1
```

原文读取测试使用虚构数据和独立的回环服务。浏览器测试额外需要 Node、Chrome 和 playwright-core，后者可通过环境变量 `PLAYWRIGHT_CORE` 指定模块目录。`PET_TEST_BROWSER` 可指定 Chrome 路径。

```powershell
python tests/run_reader_browser.py
python tests/run_reader_qt.py
python tests/run_history_browser.py
python tests/run_daily_browser.py
node tests/test_pet_browser.cjs
```

在 Windows 本地构建两种 Mac 安装包和对应 ZIP，第一次准备需要下载运行时、依赖和打包工具。已有校验通过的缓存时可省略 `--prepare`。

```powershell
python -m pip install uv ziglang==0.14.1 Pillow
python -X utf8 packaging/build_macos.py --prepare
python -X utf8 packaging/check_macos.py
python -X utf8 mac_app.py --self-test
```

结构检查覆盖安装位置、包内文件校验、启动器权限、Mach-O 架构及与便携版的一致性。Windows 自检只跑可跨平台执行的逻辑。安装包没有开发者签名和 Apple 公证，真实窗口、授权、钥匙串、登录项和通知仍需在目标设备上验证。
