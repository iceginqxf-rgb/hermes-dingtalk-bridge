---
name: hermes-dingtalk-bridge
description: 维护 Hermes Bot Chat 与钉钉、可选飞书原生私聊的文字和附件同步。排查本人身份、重复投递、飞书长连接、公开进度和 PDF 首页。Hermes 升级后检查 Mac 实时用户气泡及桌面补丁。
---

# 钉钉桥接维护

先确定目标 Bot Chat、Hermes profile、服务它的网关和一条实际消息。在安装仓库根目录令 `bridge_home` 指向这个 profile，运行 `python3 setup_bridge.py --home "$bridge_home" status`。发布版将身份绑定在 `plugin-data/dingtalk-bridge/personal.json`，按 ID 锁定会话。共享网关进程的默认目录可能属于另一个 bot。

## Hermes Desktop 升级后

1. 核对正在运行的 Mac 应用路径和对应源码。升级可能替换应用包，即使源码里仍保留补丁。优先使用已有观察或获准的测试，在打开的 Bot Chat 底部看一轮慢回复。通过的标准是钉钉用户气泡在助手首句前独立出现，回合结束、切走再回来各只有一份。新版通过即可结束这一项。
2. 如果气泡晚到，查该轮网关的 `session.info.pending`。消息还在 `queued` 时先查前一轮。确认同一输入已在首句回复前变成 `started`、`automation=false`，才处理桌面显示。
3. 在[桥接仓库](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge)的本地检出目录运行以下只读检查。`hermes_src` 指向与实际客户端对应的 Hermes 源码根目录。仓库里唯一维护的桌面补丁是 `desktop/live-user-bubble.patch`。

   ```sh
   sh desktop/check-live-bubble.sh "$hermes_src"
   ```

   | 输出 | 接下来怎么做 |
   | --- | --- |
   | `present` | 源码已具备补丁的运行时改动。先跑桌面回归，再核对实际加载的构建。 |
   | `applicable` | 新版确实缺少实时气泡时，运行 `sh desktop/check-live-bubble.sh --apply "$hermes_src"`。重复执行会识别已应用状态。 |
   | `diverged` | 上游或本机改动已改变上下文。对照当前的事件处理、会话恢复和列表去重代码，在独立副本验证新版是否已经实现相同行为。只有行为缺失才移植对应改动，并更新回归用例。 |

4. 按仓库的六组桌面测试验证消息 ID 含冒号、回合开始和重连去重。需要部署时，用这套安装的构建、签名和启动方式更新实际运行的应用。例如，支持源码构建的 Mac 可执行 `hermes desktop --build-only --force-build`，核对输出的应用路径，验证签名并重新打开该包。用第 1 步的时序复验；只能做离线回放时，在结果中标明。桌面修复可复用现有网关、配对和投递账本。[桌面测试和构建步骤](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#在独立源码副本验证)

钉钉传来的新 PDF 由桥接生成首页并与原件同条提交，点击文件入口使用 Hermes 原生打开方式。旧记录的文件入口可能显示完整路径，点开仍是原件。已停用的附件右侧预览无需随升级恢复。曾经部署过它的旧安装可以按仓库步骤撤回。[旧构建迁移](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#已经安装过旧附件补丁)

## 钉钉 CLI 模式检查

先运行 `python3 -B setup_bridge.py --home "$bridge_home" status`。已有绑定默认沿用原方式。若 `personal.json` 含 `dws_ingress`，本私聊应由网关所属系统账号运行一个 `dws event consume user_im_message_receive_o2o`，并按 profile 和机器人限定范围。此时配置 `platforms.dingtalk.enabled=false` 是预期状态。保留应用凭据和桥接的会话提交权限。共享网关可以有多个独立私聊的消费者。排查时避免停止其他订阅或整个事件总线。

- **入口与补查**。确认 DWS 本人授权和私聊可用，查看 `DWS paired consumer ready` 以及最近一次历史补查时间。用 `dws event status --event user_im_message_receive_o2o --profile "$account" --format json` 检查已配对账号。正常联网时约每 60 秒补查一次，连接未就绪或查询失败时约 15 秒重试。若近期新输入都来自 `history`，检查长连接和 DWS 版本对本人发送事件的过滤。只读历史也不可用时需恢复授权或切回 Stream。
- **按 ID 验收**。查 `dws_in` 的 `source`、`state`、`reaction`。其中 `queued` 代表已交给回执队列，`deferred.delivered=1` 才代表会话提交已确认。若回执晚到，按 `outgoing.remote_id` 判断镜像回声。机器人回复和表情分别核对，表情失败时只查机器人权限。在已授权的测试里，发一条文字，等历史补查覆盖该时间，确认一次提交、一次回复和一个机器人表情。日志和报告避免输出原文、标识符及凭据。
- **升级与回退**。保留 `personal.json`、`feishu.json`、最新账本和原始平台设置。切换命令 `python3 -B setup_bridge.py --home "$bridge_home" dingtalk cli` 只更新绑定。重载该 profile 桥接，验证订阅和补查成功，再停用该 profile 的原生钉钉平台。回退时先恢复原生平台原配置并确认连接，再执行同一命令将 `cli` 换成 `native`，重载桥接并核对旧消费者已退出。切换过程中保持会话空闲，按 ID 检查边界时段，不回放旧库。定时任务的投递目标独立管理，保留用户指定的主会话及推送。

## 根据现象定位

| 现象 | 首先核实 |
| --- | --- |
| 配对一直等待钉钉 | Stream 是否在线、允许用户是否包含本人、机器人是否可见、`pre_gateway_dispatch` 是否载入。确认在原生私聊单独发送完整口令，`pair` 选择的账号与该私聊一致。自定义 RobotCode 需在配对时指定 |
| 配对等待 Hermes | 本人是否在指定 Bot Chat 用原生输入框单发口令，是否过期。检查 `finish` 的结果；它要求一个明确的本地会话及 principal |
| 钉钉已发，桌面用户气泡晚到 | 定位 `session_admissions`。由当前 profile 的 session authority 调用 `submit` 后，活动轮应在 `session.info` 中出现 `status=started`、`automation=false`、`client.name=dingtalk` 和匹配的执行代次。若仍是 `queued`，先看上一轮。若已经开始，检查实际运行的桌面构建和会话恢复路径 |
| 钉钉里出现两轮，或本人发言变成机器人头像 | 查 `outgoing` 的 `kind=user`、DWS 当前绑定账号和发送回执。用 `openMessageId` 关联 `deferred` 回调。相同文本可能确实由人发送了两次。核实是否还有旧桥接同时工作 |
| 桌面在机器人工作时补了一句，钉钉只出现了后续回复 | 先读目标会话的 `config.get busy`。在「打断」模式，v1.4.2 起由插件接入已认证的 `session.redirect`。按 `outgoing.local_key` 中的 `/correction/` 查发送状态。Hermes 历史中的 `display_kind=steer` 也可能来自正在运行工具的 redirect。`correction-unknown` 表示网关接受情况需要核对。历史补发须确认原文、接收私聊和条数。 |
| 图文缺图，或纯图片没有进入 Bot Chat | 用 `status` 核对图片同步开关。Hermes 出站查 `attachments_v1.media` 和 `outgoing.state`，`media-unavailable` 表示图片缺失、超限或校验失败。入站查 `deferred.image_error` 及待下载数，核实机器人下载权限和绑定用户对该条消息的资源读取权限。用回执和文件哈希验一张新测试图 |
| 机器人发图后钉钉只看到本机路径 | 确认已加载 v1.2 或更新版本且已开启图片同步。查 `outgoing.kind='bot-media'`、状态和尝试次数。媒体上传连续失败四次会留下 `media-unavailable`。若已进入 `bot-in-flight` 或 `bot-unknown`，先查看原生私聊中是否已有该图片，再决定是否补发 |
| 语音、视频或文件缺失 | 用 `status` 核对附件开关。Hermes 出站查 `file.attach` 选择回执和 `file_outbox`，钉钉入站查对应消息的 `resourceRefs` 和所属 profile 的 `attachments/dingtalk-bridge/`。机器人发送查 `bot-attachment`。以接收方打开的文件、发送者和 SHA-256 验证 |
| 钉钉或飞书的配文带出本机路径 | 新版桥接的 `display.py` 用已配对会话的原始提交还原聊天显示。对照同一条消息的 `started` 和重新打开两个时点，确认配文只有原文、附件单独出现一次。若仅实时气泡仍夹带附件，检查现有 Mac 气泡补丁的附件分行部分。维护回放可设 `BRIDGE_PDF_LIVE_ROW=1 BRIDGE_MEDIA_LAYOUT=1`。 |
| 新到的 PDF 缺首页 | 核对文件同步开关、已载入的桥接版本（v1.4 起）、`doctor` 的渲染器和原 PDF 能否免密码打开。文件槽中应有原件和 `.preview/page-1.jpg`，同一次提交应有两个前置文件引用。离线回放可核对缩略图、原件和条数。[PDF 回放步骤](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#在未打补丁的桌面上回放-pdf) |
| 公开发言少了或样式不对 | 查目标 profile 的 `display.interim_assistant_messages` 和 `display.show_commentary`、`speech_cursor` 以及 `kind=bot` 记录。最终答复应跟在已提交的可见中间段后。v1.4.1 起普通文字应投递为 `sampleText`，格式化内容与嵌入图片应投递为 `sampleMarkdown`。「收到」出现宽卡片时先查正在运行的桥接版本和该条消息的类型 |
| 网关重启后只进不出 | 检查实际网关系统用户能否运行绑定的 DWS、读取其授权；检查 `plugins.entries.dingtalk-bridge.allow_gateway_injection` 和网关日志中的 `hermes.dingtalk_bridge`。归档的会话需要恢复原会话或有计划地重新配对 |

在目标主机用下面的只读查询核对回执状态。若该技能的安装目录下有 `references/diagnostics.md`，可结合本机记录的服务位置和排障命令。

```sh
bridge_store="$bridge_home/plugin-data/dingtalk-bridge"
sqlite3 -readonly -header -column "$bridge_store/delivery.sqlite" <<'SQL'
SELECT seq,kind,state,attempts,task IS NOT NULL AS has_task,
       remote_id IS NOT NULL AS has_remote_id
FROM outgoing ORDER BY seq DESC LIMIT 12;
SELECT COUNT(*) AS pending_callbacks FROM deferred WHERE delivered=0;
SQL
```

`sending` 表示个人发送已开始，`checking` 表示等待同一任务的回执。`hold` 需要核对会话或幂等窗口；`failed` 表示钉钉明确拒绝。机器人 `sent` 表示接口接受，`bot-unknown` 或 `bot-in-flight` 表示实际送达仍需核实，长文可能已部分送达。查实际会话后，按用户的决定补发缺的内容。保留账本和游标，避免重置去重依据。诊断记录只需状态、序号及时间。

## 本地回归与现场验收

机器人把图片回成纯路径时，检查这一轮的公开回复中是否有 `MEDIA:`。配对会话的 `pre_llm_call` 钩子会告诉模型如何交付附件。用普通话术让机器人把一张测试图发回来，再核对两端返回的图片。仅询问文件位置时可以直接回复路径。

原生飞书适配器已在线的 profile 可用 `feishu --profile <名称> --use-hermes-adapter` 配对。确认飞书绑定的 `ingress` 为 `hermes`，网关日志出现 `Feishu paired DM connected to Hermes adapter`。此模式复用已有连接，按消息 ID 逐条处理配对私聊，历史补查继续运行。升级原生适配器后，用同一私聊快速连发两条不同消息，核对每条只进入主会话一次。

飞书能接收机器人回复、以本人发送却返回 `99991679` 时，核对该 CLI profile 的用户令牌是否同时具有 `im:message` 和 `im:message.send_as_user`。应用端开通后，需要本人在飞书重新授权，随后核实接口实际返回的消息 ID。[飞书发送消息接口](https://open.feishu.cn/document/server-docs/im-v1/message/create)

绑定飞书的实例还应检查同一 profile 的 `plugin-data/dingtalk-bridge/feishu.json` 和 `setup_bridge.py --home "$bridge_home" status`。绑定记录保存授权时的 CLI 工作区、应用、本人、私聊和 Hermes 会话 ID，凭据由飞书 CLI 保管。

- 飞书进站按消息 ID 查看 `feishu_in`。`admitted` 表示已提交给 Thor，`echo` 表示镜像的本人消息已关联发送回执。实时通道使用 `im.message.receive_v1` 长连接，重连和周期校验从 `feishu_meta.history_sec` 续读该私聊。
- 飞书进站慢、回复快时，先用绑定工作区的 `lark-cli --profile <profile> event status --current --json` 核对事件总线和 `im.message.receive_v1` 消费者数。将 `feishu_in.created_ms` 与同一消息的 Hermes 入站或钉钉镜像首发时间比对。1.5.0 在 Mac 上可能在监听满 30 分钟后出现 `thor-feishu-events raised PermissionError`，随后靠五分钟一次的历史补读发现消息。1.5.1 起监听常驻，退出后会重新订阅。重载后核对应有一个消费者，并用一条获准的原生飞书消息验收入站延迟及去重。
- 飞书出站按 `feishu_out.local_key`、`role`、`state` 和 `remote_id` 核对。遇到 `failed` 先查拒绝码，遇到 `uncertain` 先核对实际私聊。手动删除账本或换幂等键可能导致重复。上传报权限错误时检查相应身份的 IM 资源权限。
- 附件只在一端能打开时，先用该平台的消息 ID 核对上传回执，再到目标 Hermes profile 检查入站原件。图片在图片缓存中，语音、视频和文件在 `attachments/dingtalk-bridge/` 下。钉钉和飞书各自保存成功投递的附件，发送队列中的临时数据会在确认后释放。
- 飞书缺少 🤔 时，核对机器人应用身份权限 `im:message.reactions:write_only`。1.5.2 起按原消息 ID 查 `feishu_thinking`，并比对相同会话和本人的 `session_admissions.status`。排队期间等待，实际开始后发送一次，回复后保留。已接受的插话可直接标记。分段与附件共用一枚回执。`sent` 保存 `reaction_id`，`sending` 或 `unconfirmed` 时先在原消息核对表情和署名，勿重放对话。飞书聊天内容与表情独立投递。
- 飞书 CLI 返回 `not_configured` 时，用绑定的命名 profile 确认授权工作区。网关内的 CLI 可能自动选择 Hermes 专属工作区。保留原绑定和首次启用时间，在原授权环境核对应用与账号后重载。Mac 上的即时用户气泡沿用原桌面补丁。

- 新环境无需账号即可执行离线回归。运行 `python3 -B -m unittest discover -s tests -p 'test_feishu.py'` 可检查飞书订阅恢复、消息去重和思考表情。用相同命令选择 `test_setup.py`、`test_personal.py`、`test_images.py`、`test_bot_media.py` 或 `test_files.py` 可检查安装、钉钉投递和附件。
- 完整 Python 回归需要在支持版本的 Hermes Python 环境中运行。在桥接仓库根目录将 Hermes 源码加入 `PYTHONPATH`，执行 `python3 -B -m unittest discover -s tests -v`。它使用临时数据库和模拟发送器，验证真实网关提交类型、目标会话、两端配对、回执去重、公开文字过滤和 Markdown 分块。
- 需要验证桌面时，运行随仓库附带的 `desktop/README.md` 六组测试，然后观察真实聊天正文。记录钉钉发送、本轮开始、用户气泡出现和首句回复出现的时刻。重新打开会话，确认原气泡只有一个。手机端的结果按实际使用的 Hermes iOS 或钉钉客户端分别记录。
- 若需以本人身份发新的实测消息，用用户同意的账号、目标私聊和条数。已有真实回执能解释当前问题时，直接沿用。

## 暂停、升级和回退

升级网关或桥接插件时，核对所属 profile 的启用状态、`file.attach`、会话提交接口、`session.redirect`、钉钉回调和所用 SQLite 字段。打断模式可通过网关中的 `busy redirect capture enabled` 日志确认桥接已接入。只升级桌面时，执行上面的「Hermes Desktop 升级后」步骤。[插件与宿主改动清单](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#哪些功能需要改-hermes)

1. 先看当前绑定和待确认队列。等活跃投递完成后，用目标 profile 的 `hermes plugins disable dingtalk-bridge` 暂停；命名 profile 在 `hermes` 后加 `-p <名字>`。查看 CLI 的热重载结果，必要时按当前部署约定重载服务。
2. 升级前在 profile 私有目录备份原 `plugins/dingtalk-bridge/` 和 `plugin-data/dingtalk-bridge/`。运行中的 SQLite 账本用 SQLite 备份 API 或 `.backup`；已完全停用的实例也可以整体备份数据目录。绑定和授权材料保留在本机。
3. 同一绑定格式升级，把旧源码目录移到 `plugins/` 之外，再从新仓库运行 `setup_bridge.py --home "$bridge_home" install`、按原 profile 启用并验收。回退时停用新版、恢复原源码和兼容账本；如新版已实际投递，保留最新送达证据，先核对状态再启用旧版。安装器遇到旧测试版绑定会停下，另建 profile 重新配对或有针对性地迁移身份及账本。
4. 只想停用时，禁用桥接并将 `plugins.entries.dingtalk-bridge.allow_gateway_injection` 设置为 `false` 即可。要卸载，再从该 profile 移出桥接源码目录。原生钉钉适配器、DWS 的其他用途和 Hermes 会话可继续使用。需要撤销本人授权时，先确认该 DWS 账号是否还服务其他应用，再由本人在相应账号内撤销。
