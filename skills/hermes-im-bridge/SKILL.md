---
name: hermes-im-bridge
description: 维护 Hermes Bot Chat 与钉钉、飞书私聊的同步。升级 Hermes Agent 或桥接、移植和离线回放 Mac 实时气泡补丁、检查多机器人软链接、钉钉 Stream、DWS、Lark CLI、身份、去重、定时任务、公开进度及附件时使用。
---

# Hermes 钉钉与飞书桥接维护

## 先确定范围

本技能的主文档由本机多个入口共享。按目标 profile 读取 `$bridge_home/skills/hermes-im-bridge/references/` 下的本机附记。使用 Hermes 的 `skill_view` 时可按 `linked_files` 加载相对路径。只在仓库的 `skills/hermes-im-bridge/SKILL.md` 维护通用步骤，私有配置和附记仅保留在对应 profile 中。

1. 核对 Bot Chat、所属 Hermes profile、运行网关的系统账号和安装目录。同一网关可以运行多个机器人。按 profile 分别检查，每次只处理当前一对私聊。首次安装或迁移按[安装 SOP](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/docs/INSTALL.md)执行。
2. 在仓库根目录将 `bridge_home` 设为该 profile 的实际目录，运行 `python3 -B setup_bridge.py --home "$bridge_home" status`。核对 `plugin-data/dingtalk-bridge/` 内的 `personal.json`、可选的 `feishu.json` 和 `delivery.sqlite`。两份绑定应指向同一会话和本人。报告仅列版本、接入方式、时间、计数和脱敏后的错误。
3. `status` 显示磁盘安装方式、保存的接入方式和回执。还要核实实际加载的插件版本、对应账号的消费者、最近补查和消息提交。专用私聊优先使用钉钉机器人 Stream 和飞书 Lark CLI 机器人收件。共用钉钉应用保留原生入口。飞书应用如还有其他原生业务，先保留现有部署并规划专用应用。只读检查可沿用已有回执，不用发新消息。
4. 排障时按同一条消息的 ID 对照平台创建时间、实时事件或补查、会话提交、开始处理、用户气泡和回复回执。只有本人明确允许时才代发或补发，限定账号、接收方、内容和条数。

## 新版检查要点

- 1.9.2 在附件投影时交叉核对提交路由与回执平台。纯文字不解析历史元数据。用 `tests/test_display_recovery.py` 检查跨批次坏记录、平台不匹配及隐私过滤。
- 忙时纠正输入的回归要模拟 `state_meta.get_many`，检查 `_buffer_steer` 收到的 submission 与应答 ID 是否一致。覆盖请求已结束、代次过期和非本人拒绝。详见仓库 `desktop/README.md`。若回放报缺少 `ruamel`，先核对回放子进程实际使用的 Python 是否为匹配源码的 PM 环境。
- 官方渠道插件更新和本桥接版本分别检查。不要因官方飞书更新而开启第二个收件通道。基础 PM 环境缺 SDK 时对照实际启用的插件声明和对应环境，核对 `robot_stream.py --check` 及两个平台的消费进度。
- `4de55effa943` 的消息签名在 `thread-signatures.ts` 生成。保留官方记忆化，使用 JSON 保留完整 ID，连同 `list.tsx` 的读取端一起验证。热恢复继承 `attachedTurnStartedAt`。完整回放须核实 19 个关键用例，包含冒号、换行、引号及合批去重。

## 共享插件检查

1. 从 1.9.0 起，推荐在固定的仓库根目录执行 `python3 -B setup_bridge.py --home "$bridge_home" install --link`。每个 profile 的 `plugins/dingtalk-bridge` 链接到仓库的 `bridge/`。已有独立目录按[迁移步骤](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/docs/INSTALL.md#从独立目录迁移到软链接)操作。只安装维护技能的 profile 无需安装插件。
2. `status` 应显示「共享软链接（当前仓库）」。用 `readlink "$bridge_home/plugins/dingtalk-bridge"` 核对指向。失效或指向其他位置时先确认原仓库位置、分支和版本，检查维护技能的链接。不要在断链处创建新配对。独立目录部署按文件和版本比对。
3. 每个 profile 独立保留 `config.yaml`、`.env`、`state.db`、`plugin-data/dingtalk-bridge/`、附件与技能附记。先从宿主清单的逻辑安装路径定位 profile，再解析根目录。若升级后找不到绑定，先查宿主是否把安装路径提前解析成了仓库路径。禁止把私有数据复制到共享仓库去适配。
4. 在对应网关日志查重载之后的 `DingTalk bridge registered version=… mode=link`，再查 `DingTalk robot Stream ready` 和飞书消费者。注册日志仅说明插件代码已载入。核对该 profile 的实际会话、回执、补查游标和消费者数量后再判断是否正常。

## 升级 Hermes Agent

从桥接仓库根目录运行命令。`bridge_home` 是当前 profile 数据目录，`hermes_src` 是目标 Hermes 源码根目录。通过软链接安装技能时，从共享 `SKILL.md` 的真实位置找仓库，从逻辑安装位置找各自的私有附记。优先读本机仓库的 `desktop/README.md`。若存在 `references/upgrade.local.md`，按目标 profile 单独读取，不提交到共享仓库。

1. **更新前**。区分宿主更新和桥接插件更新。只升级 Hermes Agent 时，先查更新计划、所有受影响的会话、待处理投递和即将执行的任务。在空闲窗口按下文分别备份。保留已有链接、收件方式、启用状态和绑定。无需重装桥接、重新配对或改动定时任务。记录原有失败和未知回执，禁止自动补发。
2. **隔离试装**。本次公开补丁基于 `4de55effa943`。在目标提交的独立检出目录启用匹配的 Python 和 Node 环境。验证新版的会话提交、历史投影、`file.attach`、`session.redirect` 和 UI。遇到 `steer` 参数或会话对象变化，先按真实接口更新测试替身，验证成功、拒绝和过期代次。联用 `hermes-desktop-maintenance` 时，把两个桌面改动放在同一副本测试与打包。该基线已包含插件宿主启动修复，不再叠加旧补丁。
3. **更新后逐个核对**。检查实际网关的代码版本、已服务的 profile 和更新后的注册日志。每个 profile 分别执行 `python3 -B setup_bridge.py --home "$bridge_home" doctor` 和 `status`，核对逻辑目录、`allow_gateway_injection`、双端本人和未归档的 Bot Chat。按下文检查各自收件连接、补查是否继续推进、待处理数和历史回执变化。若提示原生钉钉路由无法解析，先比对它是否属于当前绑定的会话，再结合桥接注册和实际收件判断。不要删路由或启用第二套收件。
4. **核对历史**。用已保存的同一次提交比对 `tui_gateway.server._history_to_messages` 和 `hermes_cli.web_routers.sessions._project_for_display` 的显示结果。前者经过 server 绑定，直接导入实现模块可能缺少全局依赖。两条路径均应先执行宿主的可见性过滤，保留本人配文，附件各一份，不改原始消息。仅报告数量和是否一致。

## Hermes Desktop 升级后

1. 核对正在运行的 Mac 应用路径和对应源码。升级可能替换应用包，即使源码里仍保留补丁。优先使用已有观察或获准的测试，在打开的 Bot Chat 底部看一轮慢回复。通过的标准是已绑定的钉钉或飞书用户气泡在助手首句前独立出现，回合结束、切走再回来各只有一份。新版通过即可结束这一项。
2. 如果气泡晚到，按当前协议查 `session.info` 事件的 `pending_submissions` 和恢复快照的 `pending` 或 `info.pending_submissions`。还在 `queued` 时先查前一轮。确认当前执行代次的真人输入已在首句回复前成为 `started`、`automation=false`，再处理桌面显示。保留完整输入 ID，重复事件只显示一次，同文不同 ID 要分开。官方已覆盖普通排队消息，先核对 `message.start` 的正文。历史合并行用 `submissionIds` 匹配完整输入 ID。另测两个平台仅有恢复快照的场景，普通排队测试通过还不能移除热恢复补偿。
3. 在[桥接仓库](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge)的本地检出目录运行以下只读检查。`hermes_src` 指向与实际客户端对应的 Hermes 源码根目录。仓库里唯一维护的桌面补丁是 `desktop/live-user-bubble.patch`。

   ```sh
   sh desktop/check-live-bubble.sh "$hermes_src"
   ```

   | 输出 | 接下来怎么做 |
   | --- | --- |
   | `present` | 源码已具备补丁的运行时改动。先跑桌面回归，再核对实际加载的构建。 |
   | `applicable` | 确认缺少相应行为后在隔离副本运行 `sh desktop/check-live-bubble.sh --apply "$hermes_src"`。会识别已存在且内容相同的 `external-text-prompt.ts` 或仅缺的附件改动。 |
   | `diverged` | 上游或本机改动已改变上下文。对照当前的事件处理、会话恢复和列表去重代码，在独立副本验证新版是否已经实现相同行为。只有行为缺失才移植对应改动，并更新回归用例。 |

4. 在依赖就绪的独立副本执行 `python3 -B desktop/replay.py "$hermes_src"`，运行七组会话与列表测试，再验证 PDF、图片、音视频与附件分行。`--stock` 仅回放原版 PDF。测试包括钉钉和飞书的事件、热恢复、含冒号的输入 ID 及首句出现前后的用户节点。正式更新只在确认需要时构建和部署。确认运行中 App 的路径、安装标记、签名以及渲染器里的 `liveAdmissionId` 和附件处理代码。按第 1 步复查。区分真实收件、历史只读核对、离线回放与新消息实测。[桌面测试和构建步骤](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#在独立源码副本验证)

钉钉或飞书传来的新 PDF 由桥接生成首页并与原件同条提交，点击文件入口使用 Hermes 原生打开方式。旧记录的文件入口可能显示完整路径，点开仍是原件。已停用的附件右侧预览无需随升级恢复。曾经部署过它的旧安装可以按仓库步骤撤回。[旧构建迁移](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#已经安装过旧附件补丁)

## 钉钉收件检查

按 `personal.json` 和实际进程核实唯一收件入口。`status` 的来源统计还包含切换前的旧消息。

| 配置 | 检查方法 |
| --- | --- |
| `dws_ingress.receiver=robot` | 每个 profile 只有一个 `robot_stream.py`。日志有 `DingTalk robot Stream ready`，新实时消息来源为 `robot`。此时 `platforms.dingtalk.enabled=false` 正常 |
| 无 `dws_ingress` | 首次配对或共享应用使用 `dingtalk native`。核对原生钉钉适配器的 Stream 连接，无独立收件进程 |
| 有 `dws_ingress` 但未指定 `robot` | 先查旧部署。新版安装助手会提示迁移，按下方升级步骤处理 |

保留应用凭据、本人 DWS 授权和会话提交权限。同一应用不要额外运行 `dws dev connect`，避免分走消息或额外回复。保留其他订阅和事件总线。

- **实时连接**。在网关使用的 Python 环境运行 `python3 -B bridge/robot_stream.py --check`，该命令不会连接钉钉。检查 Stream 模式是否发布、个人账号与应用是否匹配、是否存在第二个长连接。`robot` 的纯文字直接入队，富文本、附件和缺少企业字段的回调按消息 ID 查详情。排查时不要输出凭据、回调、会话 Webhook、票据或管道正文。
- **补查**。正常联网时约每 60 秒补查一次，连接未就绪或查询失败时约 15 秒重试。若新消息均来自 `history`，检查所选入口的日志和配对范围。检查 DWS 本人授权和私聊历史权限。

- **按 ID 验收**。查 `dws_in` 的 `source`、`state`、`reaction`。其中 `queued` 代表已交给回执队列，`deferred.delivered=1` 才代表会话提交已确认，对应 `status` 中的 `admitted`。若回执晚到，按 `outgoing.remote_id` 判断镜像回声。机器人回复和表情分别核对，表情失败时先查应用权限和投递错误。在已授权的测试里，发一条文字，等历史补查覆盖该时间，确认一次提交、一次回复和一个机器人表情。日志和报告避免输出原文、标识符及凭据。
- **切换收件**。按[安装 SOP 第 6 步](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/docs/INSTALL.md#6-钉钉机器人收件)操作。先停原连接，再切换并重载目标桥接。逐个机器人验收，保留定时任务的投递目标和推送。

## 根据现象定位

| 现象 | 首先核实 |
| --- | --- |
| 配对一直等待钉钉 | Stream 是否在线、允许用户是否包含本人、机器人是否可见、`pre_gateway_dispatch` 是否载入。确认在原生私聊单独发送完整口令，`pair` 选择的账号与该私聊一致。自定义 RobotCode 需在配对时指定 |
| 配对等待 Hermes | 先区分桥接、原生私聊和手机设备的口令。桥接口令由本人在指定 Bot Chat 的原生输入框单发。检查有效期和 `finish` 识别的唯一会话及 principal。网关 `hermes pairing approve` 只用于对应的网关配对 |
| 钉钉已发，桌面用户气泡晚到 | 定位 `session_admissions`。由当前 profile 的 session authority 调用 `submit` 后，活动轮应在 `session.info` 中出现 `status=started`、`automation=false`、`client.name=dingtalk` 和匹配的执行代次。若仍是 `queued`，先看上一轮。若已经开始，检查实际运行的桌面构建和会话恢复路径 |
| 钉钉里出现两轮，或本人发言变成机器人头像 | 查 `outgoing` 的 `kind=user`、DWS 当前绑定账号和发送回执。用 `openMessageId` 关联 `deferred` 回调。相同文本可能确实由人发送了两次。核实是否还有旧桥接同时工作 |
| 桌面在机器人工作时补了一句，钉钉只出现了后续回复 | 先读目标会话的 `config.get busy`。在「打断」模式，v1.4.2 起由插件接入已认证的 `session.redirect`。按 `outgoing.local_key` 中的 `/correction/` 查发送状态。Hermes 历史中的 `display_kind=steer` 也可能来自正在运行工具的 redirect。`correction-unknown` 表示网关接受情况需要核对。历史补发须确认原文、接收私聊和条数。 |
| 图文缺图，或纯图片没有进入 Bot Chat | 用 `status` 核对图片同步开关。Hermes 出站查 `attachments_v1.media` 和 `outgoing.state`，`media-unavailable` 表示图片缺失、超限或校验失败。入站查 `deferred.image_error` 及待下载数，核实机器人下载权限和绑定用户对该条消息的资源读取权限。用回执和文件哈希验一张新测试图 |
| 机器人发图后钉钉只看到本机路径 | 确认已加载 v1.2 或更新版本且已开启图片同步。查 `outgoing.kind='bot-media'`、状态和尝试次数。媒体上传连续失败四次会留下 `media-unavailable`。若已进入 `bot-in-flight` 或 `bot-unknown`，先查看原生私聊中是否已有该图片，再决定是否补发 |
| 语音、视频或文件缺失 | 用 `status` 核对附件开关。Hermes 出站查 `file.attach` 选择回执和 `file_outbox`，钉钉入站查对应消息的 `resourceRefs` 和所属 profile 的 `attachments/dingtalk-bridge/`。机器人发送查 `bot-attachment`。以接收方打开的文件、发送者和 SHA-256 验证 |
| 钉钉或飞书的配文带出本机路径 | 新版桥接的 `display.py` 用已配对会话的原始提交还原聊天显示。对照同一条消息的 `started` 和重新打开两个时点，确认配文只有原文、附件单独出现一次。若仅实时气泡仍夹带附件，检查现有 Mac 气泡补丁的附件分行部分。维护回放可设 `BRIDGE_PDF_LIVE_ROW=1 BRIDGE_MEDIA_LAYOUT=1`。 |
| 新到的 PDF 缺首页 | 核对文件同步开关、已载入的桥接版本（v1.4 起）、`doctor` 的渲染器和原 PDF 能否免密码打开。文件槽中应有原件和 `.preview/page-1.jpg`，同一次提交应有两个前置文件引用。离线回放可核对缩略图、原件和条数。[PDF 回放步骤](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#在未打补丁的桌面上回放-pdf) |
| 公开发言少了或样式不对 | 查目标 profile 的 `display.interim_assistant_messages` 和 `display.show_commentary`、`speech_cursor` 以及 `kind=bot` 记录。最终答复应跟在已提交的可见中间段后。v1.4.1 起普通文字应投递为 `sampleText`，格式化内容与嵌入图片应投递为 `sampleMarkdown`。「收到」出现宽卡片时先查正在运行的桥接版本和该条消息的类型 |
| 网关重启后只进不出 | 检查实际网关系统用户能否运行绑定的 DWS、读取其授权。检查 `plugins.entries.dingtalk-bridge.allow_gateway_injection` 和网关日志中的 `hermes.dingtalk_bridge`。归档的会话需要恢复原会话或有计划地重新配对 |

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

`sending` 表示个人发送已开始，`checking` 表示等待同一任务的回执。`hold` 需要核对会话或幂等窗口。`failed` 表示钉钉明确拒绝。机器人 `sent` 表示接口接受，`bot-unknown` 或 `bot-in-flight` 表示实际送达仍需核实，长文可能已部分送达。查实际会话后，按用户的决定补发缺的内容。保留账本和游标，避免重置去重依据。诊断记录只需状态、序号及时间。

## 飞书收件检查

- 在绑定的工作区运行 `lark-cli --profile "$feishu_profile" event status --current --json`。核对目标应用有一个 `im.message.receive_v1` 消费者，以 `--as bot` 运行。npm 启动器和 CLI 子进程可能同时出现，按应用的 `active_consumers` 与事件名计数。关闭桌面飞书不会停止网关订阅。
- `feishu.json` 省略 `ingress` 或值为 `cli` 时沿用 Lark CLI。若为 `hermes`，在确认该应用仅服务本私聊、原生连接已退出后按安装 SOP 迁移。核对原工作区、CLI 路径、应用和账号。迁移失败时恢复原版本及连接，保留首次启用时间和去重记录。

飞书能接收机器人回复、以本人发送却返回 `99991679` 时，核对该 CLI profile 的用户令牌是否同时具有 `im:message` 和 `im:message.send_as_user`。应用端开通后，需要本人在飞书重新授权，随后核实接口实际返回的消息 ID。[飞书发送消息接口](https://open.feishu.cn/document/server-docs/im-v1/message/create)

绑定飞书的实例还应检查同一 profile 的 `plugin-data/dingtalk-bridge/feishu.json` 和 `setup_bridge.py --home "$bridge_home" status`。绑定记录保存授权时的 CLI 工作区、应用、本人、私聊和 Hermes 会话 ID，凭据由飞书 CLI 保管。

- 飞书进站按消息 ID 查看 `feishu_in`。`admitted` 表示已提交给当前机器人绑定的主会话，`echo` 表示镜像的本人消息已关联发送回执。实时通道使用 `im.message.receive_v1` 长连接，重连和周期校验从 `feishu_meta.history_sec` 续读该私聊。
- 飞书进站慢、回复快时，将 `feishu_in.created_ms` 与实际入站时间对比。若延迟接近五分钟，优先检查消费者、订阅权限及重连日志。CLI 订阅常驻，断开后重订阅。周期补查约每 300 秒一次。

- 飞书出站按 `feishu_out.local_key`、`role`、`state` 和 `remote_id` 核对。遇到 `failed` 先查拒绝码，遇到 `uncertain` 先核对实际私聊。手动删除账本或换幂等键可能导致重复。上传报权限错误时检查相应身份的 IM 资源权限。
- 附件只在一端能打开时，先用该平台的消息 ID 核对上传回执，再到目标 Hermes profile 检查入站原件。图片在图片缓存中，语音、视频和文件在 `attachments/dingtalk-bridge/` 下。钉钉和飞书各自保存成功投递的附件，发送队列中的临时数据会在确认后释放。
- 飞书缺少 🤔 时，核对机器人应用身份权限 `im:message.reactions:write_only`。1.5.2 起按原消息 ID 查 `feishu_thinking`，并比对相同会话和本人的 `session_admissions.status`。排队期间等待，实际开始后发送一次，回复后保留。已接受的插话可直接标记。分段与附件共用一枚回执。`sent` 保存 `reaction_id`，`sending` 或 `unconfirmed` 时先在原消息核对表情和署名，勿重放对话。飞书聊天内容与表情独立投递。
- 飞书 CLI 返回 `not_configured` 时，用绑定的命名 profile 确认授权工作区。网关内的 CLI 可能自动选择 Hermes 专属工作区。保留原绑定和首次启用时间，在原授权环境核对应用与账号后重载。Mac 上的即时用户气泡沿用原桌面补丁。

## 定时任务与附件

- 检查任务实际的投递目标。定时任务提交给 Bot Chat 的自动输入与助手的公开回复分开核对。桥接只以本人身份同步真人输入。任务同时直投平台且已通过主会话回复同步时可能重复。变更任务目标前须先确认原意，保留需要的推送或独立收件人。
- 只问是否收到时，按要求确认收到的内容。要求回传时，选本轮指定的原件，按当前配对会话的附件提示提交一次。避免另调平台接口重复发送。先核对原件可读，再核对上传回执和接收端能否打开，PDF 首页仅用于预览。
- 机器人回复变成路径时，检查公开答复中是否有单独一行 `MEDIA:` 加完整文件路径，以及该轮 `pre_llm_call` 是否提供附件说明。区分模型的文件引用、客户端实际显示和平台发送结果。若本机有 `references/scheduled-delivery.md`，一并核对其中的调度和验收说明。

## 本地回归与现场验收

- 新环境无需账号即可执行离线回归。运行 `python3 -B -m unittest discover -s tests -p 'test_feishu.py'` 可检查飞书订阅恢复、消息去重和思考表情。用相同命令选择 `test_setup.py`、`test_robot_stream.py`、`test_dws.py`、`test_personal.py`、`test_images.py`、`test_bot_media.py`、`test_display_recovery.py` 或 `test_files.py` 可检查安装、钉钉投递和附件。
- `test_robot_stream.py` 用临时账本测试身份、落库确认、同文连发、回声、补查和切换回退。有 `dingtalk-stream` 时还会用真实 SDK 和模拟连接核对协议 ACK。
- 完整 Python 回归需要在支持版本的 Hermes Python 环境中运行。在桥接仓库根目录将 Hermes 源码加入 `PYTHONPATH`，执行 `python3 -B -m unittest discover -s tests -v`。它使用临时数据库和模拟发送器。PM 版须匹配源码和已初始化的数据根，先完成依赖激活，再隔离测试用 profile。若只在临时目录里提示找不到已提交的依赖环境，核对 `HERMES_HOME` 和启动顺序，不要对生产安装直接执行修复。见仓库 `desktop/README.md` 的命令。
- 需要验证桌面时，按 `desktop/README.md` 运行完整回放。确认报告核实 19 个关键用例，缺项时先排查测试补丁和项目筛选。现场验收记录钉钉或飞书发送、本轮开始、用户气泡出现和首句回复出现的时刻。重新打开会话，确认原气泡只有一个。手机端的结果按实际使用的 Hermes iOS、钉钉或飞书客户端分别记录。
- 若需以本人身份发新的实测消息，用用户同意的账号、目标私聊和条数。已有真实回执能解释当前问题时，直接沿用。

## 暂停、升级和回退

升级网关或桥接插件时，核对所属 profile 的启用状态、`file.attach`、会话提交接口、`session.redirect`、钉钉回调和所用 SQLite 字段。打断模式可通过网关中的 `busy redirect capture enabled` 日志确认桥接已接入。只升级桌面时，执行上面的「Hermes Desktop 升级后」步骤。[插件与宿主改动清单](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/desktop/README.md#哪些功能需要改-hermes)

1. 先核对安装方式和影响范围。更新共享仓库前，列出指向该仓库的全部 profile，记录 `git rev-parse HEAD`、工作区改动及原启用状态。先用独立检出目录测试新版。命名 profile 在 `hermes` 后加 `-p <名字>`。逐个检查 `status` 和活跃会话，等待投递完成。修改共享源码前用 `hermes plugins disable dingtalk-bridge` 暂停所有受影响的已启用实例，确认连接退出。只迁移一份独立目录时仅处理该 profile，可按本机网关支持的方式在空闲时切换并立即热重载。
2. 在各自的 profile 私有目录备份 `plugin-data/dingtalk-bridge/`。运行中的 SQLite 账本用 SQLite 备份 API 或 `.backup`。完全停用的实例也可整体备份数据目录。旧独立副本等到安装 SOP 的迁移步骤再移出 `plugins/`。软链接记录原指向和提交号。绑定和授权材料保留在本机。
3. 若提示「需迁移」，先按[升级前检查](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/docs/INSTALL.md#升级前检查)处理。钉钉旧个人监听和飞书原生接管已移除。若绑定格式无法识别，先核对身份与账本，保留原部署。
4. [共享仓库只更新一次](https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/docs/INSTALL.md#更新共享仓库)。首次迁移用 `install --link`，已有正确链接可直接复用。逐个执行 `python3 -B setup_bridge.py --home "$bridge_home" doctor` 和 `status`，检查技能主文档链接和本机 `references/`。按原启用状态逐个恢复、核对热重载和收件。只改文档时无需重载网关。
5. 单独回退时暂停该实例，将链接本身移出 `plugins/`，恢复原独立副本或另行检出的兼容版本。所有实例一起回退时才切换共享仓库版本。保留最新账本和配对，核对回执与兼容性后再启动。切勿在链接目录内覆盖文件或递归删除共享源码。
6. 只想停用时，禁用桥接并将 `plugins.entries.dingtalk-bridge.allow_gateway_injection` 设置为 `false` 即可。要卸载，再从该 profile 移出桥接链接本身或独立目录。专用 CLI 接入停用后，如需继续使用原生收件，恢复该 profile 原先的平台设置并核对连接。原生钉钉适配器、DWS 的其他用途和 Hermes 会话可继续使用。需要撤销本人授权时，先确认该 DWS 账号是否还服务其他应用，再由本人在相应账号内撤销。
