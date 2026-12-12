# 给安装 bot 的 SOP

目标是让指定用户在一个 Hermes Bot Chat 和自己的钉钉机器人私聊中接续同一段对话。机器人应用负责收消息和回复。DWS 的用户 OAuth 授权负责把 Hermes 的文字和主动附上的附件发成用户本人的钉钉气泡。

## 1. 找准网关和 profile

在**实际运行 Hermes 网关的主机**上，用运行服务的系统账号执行。需要一台运行 Hermes 网关的 macOS 或 Linux 主机。安装助手可用 Python 3.9+，桥接运行时使用该网关已有的 Python 环境。先让用户在 Hermes 桌面打开目标 bot 的 Bot Chat，确认手机也连接同一网关和会话。钉钉 Stream 从网关向外建连，这个桥接本身无需新增公网端口、域名或隧道。

克隆本仓库，后面的命令都在仓库根目录运行。

```sh
git clone https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge.git
cd hermes-dingtalk-bridge
hermes profile list
```

下文的 `h` 表示**管理选中 profile 的 Hermes CLI**。根据上一步的实际结果在当前 shell 选用一段。命名 profile 示例中的 `example` 要换成用户选择的名字。若使用自定义根目录或服务目录，`bridge_home` 指向该实例已有 `config.yaml` 和 `state.db` 的实际路径。

```sh
# 命名 profile
bridge_profile=example
bridge_home="$HOME/.hermes/profiles/$bridge_profile"
h() { hermes -p "$bridge_profile" "$@"; }
```

```sh
# 默认 profile
bridge_home="${HERMES_HOME:-$HOME/.hermes}"
h() { hermes -p default "$@"; }
```

通过 `h plugins list` 和 `h gateway status` 检查既有配置。确认用户选择的是哪一个企业账号和哪一个机器人；遇到重名再询问。该会话未来新发的文字和主动附上的图片会通过本人身份自动发往该私聊，用户应明确同意这一用途。凭据在本机向导或钉钉授权页输入。

## 2. 接通钉钉机器人

**已有可以私聊的机器人**，核实当前 profile 的 `dingtalk` 适配器、Stream 接收和允许用户范围后直接到第 3 步。复用该应用和机器人。

**从零开始**，安装 Nous Research 发布的 Hermes Labs 适配器，进入向导选 DingTalk，按提示让用户用手机钉钉扫码。Labs 将此插件列为社区维护。较早版本将 DingTalk 内置在 Hermes 中，这类安装要另行核对网关能力。[适配器说明与向导](https://github.com/NousResearch/hermes-labs-plugins/blob/main/dingtalk/README.md)

```sh
h plugins install dingtalk
h gateway setup
```

如果组织需要管理员手工开通，按下面的顺序操作。

1. 在企业内部应用中创建或打开应用，添加「机器人」能力。选择 **Stream 模式**接收消息，在应用版本中设置可见范围包含使用者并发布。[钉钉开发者后台](https://open-dev.dingtalk.com/)
2. 将应用的 Client ID / Client Secret 用向导保存到目标 profile 的 `.env`。桥接读取 `DINGTALK_CLIENT_ID` 和 `DINGTALK_CLIENT_SECRET`。如果原适配器只在 YAML 的 `extra` 中保存凭据，可在本机通过向导写入同一对值。`DINGTALK_ALLOWED_USERS` 应包含目标员工的 ID，并保留其他原有配置。
3. 核对机器人具有「企业内机器人发送消息」对应权限，确保机器人能向这位员工发私聊。主动发 Markdown 走此接口，接收图片还需要机器人应用有下载机器人收到的消息文件的权限。[机器人单聊发送接口](https://open.dingtalk.com/document/development/chatbots-send-one-on-one-chat-messages-in-batches)

## 3. 授权本人的 DWS CLI

检查 `dws version`。已经安装就复用。需要安装时可选择官方稳定版；已有 npm 环境的机器可以只装 CLI。二进制发行包和 Homebrew 方式见上游说明。[DWS 官方安装方法](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli#installation)

```sh
DWS_NO_SKILLS=1 npm install -g dingtalk-workspace-cli
dws version
```

在**网关的系统账号**下运行 `dws profile list`。若目标企业账号已授权，直接复用。否则让用户在自己的钉钉账号完成授权。在远程服务器上使用设备码流程。

```sh
dws auth login            # 本机有浏览器
# 或者
dws auth login --device   # SSH / 无头网关
```

授权需要涵盖本人身份发送消息、查发送回执，查询机器人和单聊目标，以及上传图片及文件、读取本人私聊消息和下载其中的附件。首次使用出现权限申请时，按 DWS 的授权提示由本人或企业管理员确认。用 `dws profile list` 核对企业与用户。多账号会在配对时显式选择，无需变更其他工具的默认账号。

## 4. 安装桥接到选中的 profile

```sh
python3 setup_bridge.py --home "$bridge_home" doctor
python3 setup_bridge.py --home "$bridge_home" install
h config set plugins.entries.dingtalk-bridge.allow_gateway_injection true
h plugins enable dingtalk-bridge
```

`doctor` 会检查数据库字段、DWS 路径和机器人应用凭据是否存在。`install` 会复制桥接运行所需的文件。重跑相同版本会复用，遇到其他版本会保留原目录并提示升级方法。设置的权限用于把已配对用户的输入提交到其 Bot Chat。

把配套维护技能装到同一个 profile。升级仓库后重跑这两行即可更新同名技能，并保留该目录下的本机排障笔记。

```sh
install -d "$bridge_home/skills/hermes-dingtalk-bridge"
install -m 644 skills/hermes-dingtalk-bridge/SKILL.md "$bridge_home/skills/hermes-dingtalk-bridge/SKILL.md"
```

查看 `plugins enable` 的输出确认当前网关已载入。若网关未运行，先启动部署中负责这个 profile 的服务。若 CLI 提示需重启，等当前对话完成后按该部署的方式重载或重启**服务此 profile 的网关**；共享网关需考虑其他会话。尚未完成配对时普通钉钉消息继续交给原适配器。

## 5. 两个聊天框各确认一次

将下面的名字改为钉钉中机器人的**准确显示名**。

```sh
python3 setup_bridge.py --home "$bridge_home" pair --bot '我的机器人'
```

如果有多个 DWS 账号，在 `pair` 后加 `--account '选中的完整 profile'`。如果机器人重名，在选定的账号下运行 `dws chat bot find --query '显示名' --profile '选中的完整 profile' --format json`，用 `--bot-id '选定的 botOpenDingTalkId'` 替换 `--bot`。这一步只查询并核实私聊。自定义 RobotCode 的应用可加 `--robot-code`。需要指定 CLI 路径时，`--dws /path/to/dws` 放在子命令前。

请用户把输出的 `Hermes 配对 …` **单独作为完整的一条消息**，在以下两个位置各发送一次，顺序随意，有效期 15 分钟。

- 在 Hermes 桌面或 iOS，点进**想同步的那个 Bot Chat**，使用聊天输入框发送。
- 在钉钉，在**自己与所选机器人**的一对一原生聊天框发送。

安装 bot 随后完成绑定并检查状态。

```sh
python3 setup_bridge.py --home "$bridge_home" finish
python3 setup_bridge.py --home "$bridge_home" status
```

若只收到一边，请补齐对应一边，再运行 `finish`。口令过期再执行 `pair` 获得新口令。两端都核对成功才会开始同步；已有历史消息从当前游标之前跳过。绑定保存的是这一次确认的会话 ID，其他同名 Bot Chat 不会被自动选中。

## 6. 开启语音、视频和文件

配对完成后，如果用户已同意同步主动选中的附件，运行下面的命令，然后按第 4 步重载目标 profile 的网关插件。升级已有绑定可以复用原来的 DWS 用户授权和机器人应用凭据。需要的能力包括机器人媒体上传与下载、本人上传文件和读取私聊中的文件。

```sh
python3 setup_bridge.py --home "$bridge_home" files on
python3 setup_bridge.py --home "$bridge_home" status
```

在 Hermes 使用附件选择器，在钉钉使用原生聊天框。机器人可以用一行 `MEDIA:/完整路径/文件名` 回复文件，有空格时给路径加双引号。单件最多 20 MiB。网关有 FFmpeg 时，机器人能发原生语音和带预览的 H.264 MP4，其他格式可以作为文件投递。运行 `files off` 并重载可以关闭新增附件同步。

**附件存在哪里？** 钉钉和飞书各自保存成功投递到本平台的附件。例如，你从钉钉发一个 PDF，网关会把原件下载到 Hermes，再上传到已配对的飞书私聊。同步完成后，即使网关离线，你仍可以在各自的平台打开尚可访问的附件。

**钉钉发来的 PDF** 在 v1.4 起随文件同步自动生成首页。macOS 网关自带 PDFKit。Linux 网关用 `pdftoppm`，Debian / Ubuntu 的软件包名为 `poppler-utils`。运行 `doctor` 可查看网关使用的渲染器。已有配对且已开启文件同步的用户只需升级桥接。加密或无法渲染的 PDF 仍可点开原件。

## 7. 三个方向的验收

1. 在钉钉发「第一条同步验收，请等几秒再回复」。盯住已打开的 Hermes 会话正文，确认 **用户气泡先出现**，再看机器人的首句和最终回复。上一轮尚在运行时，新消息先排队，等轮到它再看气泡。
2. 从 Hermes 发送另一条短文字；在钉钉应看到**本人头像**和一个新的用户气泡，机器人只回答一轮。重新进入同一会话，确认没有重复气泡。
3. 用一张无私人内容、写有短字的测试图。从 Hermes 发图片加文字，核对钉钉用本人身份收到图文并能打开图片。再从钉钉只发该图，查看 Hermes 用户气泡和图片，确认每次只开始一轮。
   另外让机器人在回复里用 Hermes 的 `MEDIA:` 图片指令发一张测试图。核对钉钉的发送者是机器人，正文里看得到同一张图，前后配文顺序正确。
4. 如使用 iOS，在手机打开相同 Bot Chat 确认收发。若要验公开进度和 Markdown，请让 bot 在一次工具操作前说一句公开说明，最后回复一个小标题和两行列表。照原 profile 设置检查哪些发言可见。让机器人只回「收到」时，钉钉应显示随正文收缩的原生文字气泡。
5. 用无私人内容的短音频、短视频和文档，从 Hermes、钉钉和机器人各发一轮。核对发送者、附件数和内容，点开语音和视频，再下载文档比较文件哈希。每条钉钉用户消息只应在 Hermes 开启一轮。
6. PDF 选一份两页内容不同的测试件。确认 Hermes 同一条用户消息内出现第一页缩略图，点文件入口能翻到第二页，上一轮回执或重复回调不会多出一条。也可以先用离线回放验收原版桌面组件。[离线 PDF 验收](../desktop/README.md#在未打补丁的桌面上回放-pdf)
7. 若 Mac 总是等到回答完成才出现用户气泡，让 bot 用上面安装的技能检查正在运行的桌面构建。若卡在发送或出现重复，查看发送账本状态。[宿主改动清单](../desktop/README.md#哪些功能需要改-hermes) · [维护技能](../skills/hermes-dingtalk-bridge/SKILL.md)

从 v1.0 升级的现有绑定沿用原来的文字范围。按[维护步骤](../skills/hermes-dingtalk-bridge/SKILL.md)升级源码并保留账本。用户同意同步其图片后，运行 `python3 setup_bridge.py --home "$bridge_home" images on`，再重载该 profile 的桥接。改用 `images off` 并重载可恢复文字范围。新配对默认包含图片。

从 v1.1 升级到 v1.2 可复用原配对和应用授权。已开启图片同步的会话在重载后也会同步机器人新回复中的本机图片。

请用户亲自发验收消息，或按用户明确授权的账号、对象和条数代发。交付时分别报告已实际观察的客户端和未测试的客户端。

## 可选的钉钉 CLI 接入

1.6.0 起，已配对的本人机器人私聊可以把日常收发都交给 DWS。首次配对仍使用原生 Stream 来核实两端身份。使用前核对目标 profile 是否还有其他用户、群聊或依赖原生钉钉投递的定时任务。停用平台会影响这些用途，先确认迁移范围。保留应用凭据与个人授权。

1. 在网关所属系统账号下检查 `dws event consume --help`、`dws api --help`。本人账号需要指定私聊的事件订阅、消息详情及历史权限。机器人应用需要单聊发送、媒体上传和表情回复权限。确认本机可读取绑定的 DWS 账号。备份当前配置、绑定、插件和 SQLite 账本。
2. 等会话和投递队列空闲，在仓库根目录运行下列命令。安装助手验证账号和单聊，首次启用时记录起始时间。重复执行会保留原起点。

   ```sh
   python3 -B setup_bridge.py --home "$bridge_home" dingtalk cli
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

3. 按第 4 步重载该 profile 的桥接。核对日志里的 `DWS paired consumer ready` 及 `status` 的补查时间。确认成功后，在该 profile 的平台设置中将 `platforms.dingtalk.enabled` 设为 `false`，让网关应用此配置。保留 `dingtalk-bridge` 插件和应用凭据。检查飞书及其他平台仍在线。
4. 按第 7 步验收，等待一次历史补查，确认一条输入只触发一轮。若实时事件停止投递，补查能否恢复消息取决于 DWS 私聊历史权限。若需回退，先恢复该 profile 的原生平台设置并核实 Stream 已连接，执行 `python3 -B setup_bridge.py --home "$bridge_home" dingtalk native`，再重载该 profile 的桥接。保留最新账本。

## 可选接入飞书私聊

1. 先确认上述钉钉配对已完成，目标 Hermes 会话可以接收新消息。确认本人愿意把这段会话以后的公开发言和已启用的附件同步到两个平台的本人私聊。
2. 在飞书开放平台创建企业自建应用，启用机器人，设置可用范围并发布。应用身份需要机器人发消息、接收发给机器人的单聊、上传和读取 IM 附件的权限。本版使用 `im:message:send_as_bot`、`im:message.p2p_msg:readonly`、`im:resource`。在「事件与回调」选择长连接，订阅 `im.message.receive_v1`。应用由机器人接收事件，网关主动连出。[飞书开放平台](https://open.feishu.cn/app)
3. 在网关的系统账号下安装官方 `lark-cli`，为这个应用建立命名 profile。App Secret 由 CLI 从标准输入接收。打开本人与该机器人的单聊，在开放平台的用户身份权限中开通下面列出的权限，再完成个人授权。飞书以本人身份发送消息需要同时授予 `im:message` 和 `im:message.send_as_user`。前者在界面上称为「读取与发送单聊、群组消息」，桥接按配对私聊 ID 和本人 ID 筛选。使用 `auth status --verify` 检查两种身份。[官方发送消息接口](https://open.feishu.cn/document/server-docs/im-v1/message/create) · [官方 CLI](https://github.com/larksuite/cli)

   ```sh
   feishu_profile=thor-bridge    # 替换为已配置的飞书 CLI profile 名称
   lark-cli --profile "$feishu_profile" auth login --scope "im:chat:read im:message im:message.send_as_user im:message.p2p_msg:get_as_user im:resource"
   ```
4. 在完成上述授权的 CLI 工作区里运行以下命令，把同一 Hermes 会话与该帐号的机器人私聊配对。安装器从 API 核对双方身份及会话 ID。然后通过现有网关重载此 profile 的插件。飞书入口由此桥接消费，同一机器人只运行一个事件处理器。

   ```sh
   python3 -B setup_bridge.py --home "$bridge_home" feishu --profile "$feishu_profile"
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

   如果这个 profile 的 Hermes 原生飞书通道已经连接同一应用，在上面的 `feishu` 配对命令末尾加 `--use-hermes-adapter`。桥接会从已有连接逐条接收配对私聊，群聊和其他私聊继续由原适配器处理。

5. 在两个私聊分别用不同的短语发一轮，再从 Hermes 发第三个短语。核对每轮的本人输入、Thor 回复和出现次数。用小附件验证图片、语音、视频和 PDF，下载 PDF 比较内容。三个入口共用已有 Bot Chat 的会话历史，手机和桌面均选择同一 Thor 会话。

要在飞书看到 Thor 开始处理的回执，在「权限管理 → 应用身份权限」开通「发送和删除消息表情回复」`im:message.reactions:write_only`，并按控制台提示使权限生效。1.5.2 起，Thor 开始处理时会给本人在配对私聊的原消息加 🤔，从桌面、手机或钉钉同步过去的本人消息也适用。排队时会等到轮到这条消息，回复后保留表情作为回执。[飞书表情回复接口](https://open.feishu.cn/document/server-docs/im-v1/message-reaction/create)
