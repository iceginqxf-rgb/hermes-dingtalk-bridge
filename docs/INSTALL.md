# 给安装 bot 的 SOP

把一个 Hermes Bot Chat 和本人在钉钉、飞书的机器人私聊连起来。每个 Hermes profile 单独安装、配对和验收。只需要钉钉时，跳过第 7 步。

| 当前状态 | 从这里开始 |
| --- | --- |
| 第一次安装 | 第 1 步。先用 Hermes 原生钉钉适配器配对，再切到独立的机器人收件程序 |
| 已有桥接，要升级或改用 CLI | 第 1 步核对目标，按[维护技能](../skills/hermes-dingtalk-bridge/SKILL.md#暂停升级和回退)更新插件，再到第 6 或第 7 步。保留原配对和账本 |
| 同一应用还在服务群聊、其他人或定时任务 | 先列出现有用途。钉钉可继续使用 Stream，飞书可复用已有连接。不要直接关闭仍被其他业务使用的平台 |
| 只想检查运行状态 | 第 1 步和第 8 步的只读检查。无需登录新账号、发消息或重置绑定 |

**需要本人参与的环节**包括选择目标账号与私聊、确认自动同步范围、按平台提示扫码授权，以及首次配对时发送同一条口令。公开回复和附件会传入已配对的平台。未获明确授权时，让用户自己发验收消息。应用密钥、验证码、私聊标识和本机配置均留在本机。

## 1. 找准网关和 profile

在实际运行网关的 macOS 或 Linux 主机上，用服务所属的系统账号操作。安装助手使用 Python 3.9 或更新版本，插件运行在 Hermes 的 Python 环境。手机和桌面选中同一网关上的同一个 Bot Chat。长连接由网关主动建立，桥接无需新增公网端口。

已有检出目录可直接使用。首次下载时运行以下命令。

```sh
git clone https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge.git
cd hermes-dingtalk-bridge
hermes profile list
```

从仓库根目录执行后面的操作。命名 profile 请将 `example` 换成确认过的名称。默认 profile 选用第二段。自定义根目录以服务实际使用的 `config.yaml` 和 `state.db` 为准。

```sh
# 命名 profile
bridge_profile=example
bridge_home="$HOME/.hermes/profiles/$bridge_profile"
bridge_hermes() { hermes -p "$bridge_profile" "$@"; }
```

```sh
# 默认 profile
bridge_home="${HERMES_HOME:-$HOME/.hermes}"
bridge_hermes() { hermes -p default "$@"; }
```

```sh
bridge_hermes plugins list
bridge_hermes gateway status
python3 -B setup_bridge.py --home "$bridge_home" status
```

如果状态显示已有配对，核对该 profile 的本人和会话。已配对的实例跳过 `pair` 和 `finish`。检查原生钉钉、飞书平台是否在用，记录原始启用状态和定时任务投递目标。升级或切换前先按维护技能备份。

## 2. 接通钉钉机器人

已能私聊的机器人可以复用。确认机器人所属的应用、允许用户范围和 Stream 连接。尚未安装适配器时，通过 Hermes Labs 安装 `dingtalk`，在向导里选择 DingTalk 并按提示扫码。[适配器说明](https://github.com/NousResearch/hermes-labs-plugins/blob/main/dingtalk/README.md)

```sh
bridge_hermes plugins install dingtalk
bridge_hermes gateway setup
```

需要手工配置时，在[钉钉开发者后台](https://open-dev.dingtalk.com/)完成以下步骤。

1. 为企业内部应用添加机器人能力。接收方式选 **Stream 模式**，将使用者加入可见范围并发布。核对该应用只有一个实际处理此私聊的 Stream 接收端。[机器人接收消息](https://opensource.dingtalk.com/developerpedia/docs/learn/bot/appbot/receive/)
2. 用向导把应用凭据保存到目标 profile 的 `.env`。桥接读取 `DINGTALK_CLIENT_ID` 和 `DINGTALK_CLIENT_SECRET`。若原适配器仅在 YAML 的 `extra` 保存凭据，在本机写入同一对值。`DINGTALK_ALLOWED_USERS` 应包含目标员工，保留原有的访问限制。
3. 核对机器人单聊发送、媒体上传下载、表情回复权限。所需权限由有权限的管理员开通。确认当前 profile 的适配器已连接，再继续。[机器人单聊发送接口](https://open.dingtalk.com/document/development/chatbots-send-one-on-one-chat-messages-in-batches)

## 3. 授权本人的 DWS CLI

已安装 DWS 时复用现有版本。首次安装可选用下面的 npm 命令，也可按[官方安装说明](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli#installation)安装发行包。

```sh
DWS_NO_SKILLS=1 npm install -g dingtalk-workspace-cli
dws version
dws profile list
```

目标企业账号已授权时跳过登录。否则让本人按环境选择一种方式授权。企业内机器人应用和本人的 OAuth 分别负责机器人身份和本人身份。

```sh
dws auth login           # 本机浏览器
# 或
dws auth login --device  # 无桌面环境
```

本人授权需覆盖查询本人、机器人和指定单聊，按消息 ID 读取详情、历史、附件，上传并发送本人消息，查询发送回执。仅旧版 `dingtalk cli` 入口需要该私聊的个人事件订阅。执行 `dws profile list` 复核企业和用户，记下完整账号名为 `account`。多账号环境保留当前默认账号。

## 4. 安装桥接和维护技能

```sh
python3 -B setup_bridge.py --home "$bridge_home" doctor
python3 -B setup_bridge.py --home "$bridge_home" install
bridge_hermes config set plugins.entries.dingtalk-bridge.allow_gateway_injection true
bridge_hermes plugins enable dingtalk-bridge
```

`doctor` 检查数据库字段、DWS 程序和凭据配置。`install` 仅安装桥接源码。相同版本可复用，遇到其他版本会保留原目录并提示升级。会话提交权限让已配对的输入进入指定 Bot Chat。

在同一 profile 安装维护技能。已有本机定制说明时先备份并比对差异，将本机专用部分保留在 `references/` 中，再更新主文档。以下命令保留同目录的其他文件。

```sh
skill_dir="$bridge_home/skills/hermes-dingtalk-bridge"
install -d "$skill_dir"
install -m 600 skills/hermes-dingtalk-bridge/SKILL.md "$skill_dir/SKILL.md"
```

**后文的重载**只针对选中的 profile。优先使用现有部署的插件热重载。也可在目标会话空闲、投递已确认后，依次运行 `bridge_hermes plugins disable dingtalk-bridge` 和 `bridge_hermes plugins enable dingtalk-bridge`，核对网关已载入。若部署要求重启，先检查共享网关上的其他会话。不要额外启动第二个网关。

## 5. 两个聊天框各确认一次

在本机把 `account` 设为第 3 步选中的 DWS 完整 profile，把机器人名换成准确显示名。

```sh
account='这里换成第 3 步的完整 profile'
python3 -B setup_bridge.py --home "$bridge_home" pair --account "$account" --bot '我的机器人'
```

机器人重名时，用 `dws chat bot find --query '显示名' --profile "$account" --format json` 核实，再用 `--bot-id '选定的 botOpenDingTalkId'` 替换 `--bot`。自定义 RobotCode 的应用可加 `--robot-code`。指定 CLI 路径时，将 `--dws /path/to/dws` 放在子命令前。

请本人把输出的 `Hermes 配对 …` **作为单独的一条完整消息**，在以下位置各发一次。顺序随意，15 分钟内有效。

- Hermes 桌面或 iOS 中想同步的那个 Bot Chat。
- 钉钉中本人与所选机器人的一对一私聊。

```sh
python3 -B setup_bridge.py --home "$bridge_home" finish
python3 -B setup_bridge.py --home "$bridge_home" status
```

只收到一边时补齐另一边，再运行 `finish`。过期后重新执行 `pair`。安装助手会核实唯一的会话、本人身份和两端口令，支持桌面已接管、最初由 CLI 创建的唯一 Bot Chat。成功后从配对游标开始处理新消息。

**同步范围**。新配对默认开启图片。已有纯文字绑定经本人同意后使用 `images on`。语音、视频和普通文件需要另行开启。开启或关闭后重载该 profile。

```sh
python3 -B setup_bridge.py --home "$bridge_home" files on
python3 -B setup_bridge.py --home "$bridge_home" status
```

可用 `images off` 和 `files off` 分别关闭。单件文件最多 20 MiB。网关有 FFmpeg 时可生成语音和带封面的兼容视频。PDF 首页在网关生成，macOS 使用 PDFKit，Linux 可安装提供 `pdftoppm` 的 `poppler-utils`。加密或无法预览的 PDF 仍可打开原件。两个平台各自保存收到的附件，Hermes 也会在相应 profile 中保留入站文件。

## 6. 钉钉机器人收件

推荐专用私聊使用 `dingtalk robot`。同一个应用同时开两个机器人 Stream 连接可能分走消息。若原生钉钉平台还要服务群聊、其他人或独立直投，先保留原生入口，跳到第 7 步。[接入方式对比](ARCHITECTURE.md#钉钉-cli-与飞书-cli-的区别)

1. 升级时先确认该 profile 已装有 `1.7.0` 或更新的桥接，保存绑定和账本。检查网关账号的 `dws api --help`、DWS 本人登录、机器人凭据和定时任务目标。保持原任务设置。
2. 在网关实际使用的 Python 环境里执行以下命令。`--check` 只检查依赖，不连接钉钉。缺少 `dingtalk-stream` 时先确认已完成第 2 步，并确认运行命令的 Python 与网关环境相同。

   ```sh
   python3 -B bridge/robot_stream.py --check
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

3. 等待当前对话和投递队列空闲。**从旧版 DWS 个人订阅迁移**时，保持原生钉钉平台关闭。**从 Hermes 原生适配器迁移**时，记下原状态，将这个 profile 的 `platforms.dingtalk.enabled` 设为 `false`，让网关应用设置，确认原连接退出。保留应用凭据和桥接的会话提交权限。首次切换时暂停发消息，直到确认新连接就绪。
4. 在同一个 Python 环境中保存收件方式。安装助手会核对本人、组织、应用、私聊和历史读取权限。首次启用记录起点，在 `cli` 和 `robot` 之间切换会保留原起点、回执和游标。

   ```sh
   python3 -B setup_bridge.py --home "$bridge_home" dingtalk robot
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

5. 仅重载目标 profile 的桥接。可以在会话空闲时依次运行 `bridge_hermes plugins disable dingtalk-bridge` 和 `bridge_hermes plugins enable dingtalk-bridge`，检查实际热重载结果。确认此 profile 只有一个 `robot_stream.py` 进程，日志出现 `DingTalk robot Stream ready`，原来的个人订阅已经退出，`status` 的历史补查时间持续更新。不要手动再启动一个收件程序。逐个机器人迁移，每个通过第 8 步验收后再继续。

**回退到原入口**

- 原先使用 DWS 个人订阅时，执行 `python3 -B setup_bridge.py --home "$bridge_home" dingtalk cli` 并重载该 profile 的桥接。检查 `DWS paired consumer ready` 和该私聊的 `user_im_message_receive_o2o` 消费者。此入口依赖 DWS 能送达本人发给机器人的事件。
- 原先使用 Hermes 原生平台时，先暂停桥接并确认 `robot_stream.py` 已退出，执行 `python3 -B setup_bridge.py --home "$bridge_home" dingtalk native`，恢复原平台设置并启用桥接。核对原生 Stream 已连接。首次切换失败时也按原入口恢复。

回退时保留最新数据库、绑定和其他机器人的进程。不要清空共享事件总线。

## 7. 可选接入飞书私聊

先确认本人同意把同一 Bot Chat 的新输入、公开回复和已启用的附件同步到飞书私聊。飞书使用独立应用、独立的 Lark CLI profile 和本人授权。

1. 在[飞书开放平台](https://open.feishu.cn/app)创建或复用企业自建应用。启用机器人，设置可见范围。应用身份配置 `im:message:send_as_bot`、`im:message.p2p_msg:readonly`、`im:resource`。如需 🤔，加 `im:message.reactions:write_only`。在「事件与回调」选择长连接并订阅 `im.message.receive_v1`，按平台提示完成连接检查和发布。[发送消息](https://open.feishu.cn/document/server-docs/im-v1/message/create) · [表情回复](https://open.feishu.cn/document/server-docs/im-v1/message-reaction/create)
2. 在网关系统账号下按[官方 Lark CLI 文档](https://github.com/larksuite/cli)安装 `lark-cli`，为该应用配置命名 profile。通过 CLI 的安全输入方式提供应用密钥。本人在客户端打开一次与该机器人的私聊。开通下列用户权限后完成授权。本人发消息需同时具备 `im:message` 和 `im:message.send_as_user`。

   ```sh
   feishu_profile=example-bridge    # 换成已配置的 Lark CLI profile
   lark-cli --profile "$feishu_profile" auth login --scope "im:chat:read im:message im:message.send_as_user im:message.p2p_msg:get_as_user im:resource"
   lark-cli --profile "$feishu_profile" auth status --verify
   ```

3. 核对用户和机器人两种身份可用。在授权时使用的 CLI 工作区运行以下命令。新绑定默认由 Lark CLI 以机器人身份接收消息。已有绑定不带模式参数时保留原入口。

   **已有同应用的 Hermes 原生飞书连接时**，先核实用途。专用私聊迁移时，在空闲期停用该 profile 的原生飞书平台，确认旧连接退出后再执行下面的 `--use-cli`。如果群聊等仍需要原生连接，改用 `--use-hermes-adapter` 复用它。回退时先停止桥接监听，恢复原平台设置，再以原方式绑定并重载。两种方式切换时核对原身份和会话，不重置补查起点。

   ```sh
   python3 -B setup_bridge.py --home "$bridge_home" feishu --profile "$feishu_profile" --use-cli
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

4. 重载桥接。在 CLI 模式用 `lark-cli --profile "$feishu_profile" event status --current --json` 检查对应应用有一个消息消费者。原生复用模式由已有连接接收，避免额外开启第二个监听器。桌面飞书客户端可关闭，网关和接收端要持续在线。

## 8. 验收与交付

先执行 `python3 -B setup_bridge.py --home "$bridge_home" status`。这里显示保存的接入方式和账本状态。是否在线还需要核对第 6、7 步的消费者及日志。只有得到明确的账号、对象和条数授权时，安装 bot 才代发测试消息。

| 检查 | 通过标准 |
| --- | --- |
| 每个已接入的私聊分别发一句不同的文字 | 对应用户气泡先于机器人首句出现，另一私聊由本人身份同步。等待一次补查、重开会话后仍只触发一轮 |
| 核实钉钉机器人收件 | `robot` 模式下新消息的 `dws_in.source` 应为 `robot`。用该消息 ID 核对 `deferred.delivered=1` 和一次会话提交。若持续只看到 `history`，说明靠补查收到，需要排查实时连接 |
| 从 Hermes 桌面或手机发一句文字 | 各私聊显示本人头像。机器人署名正确，短句用普通气泡，带格式的回复保留 Markdown |
| 进度和表情 | 只同步配置允许的公开发言。钉钉桥接的 🤔 说明桥接已接收，飞书的 🤔 通常等到这条消息实际开始处理 |
| 每个方向试一张带配文的非私人图片 | 检查图片和正文各一份，用户写的链接保留。机器人回图用独立一行 `MEDIA:/完整路径/文件名`，含空格时给路径加双引号 |
| 已开通音频、视频或文件 | 以每个发送身份核对附件数量、可播放性和下载文件。两页 PDF 应在同一条消息里显示首页缩略图并能打开完整原件 |
| 桌面气泡或附件排版异常 | 先用[维护技能](../skills/hermes-dingtalk-bridge/SKILL.md)核对网关已开始的提交，再检查[Mac 补丁与离线回放](../desktop/README.md)。只在确认需要时改动桌面构建 |

交付时列清已验证的入口和客户端、尚未实测的步骤，以及仍在使用的原生平台。多机器人按不同 profile 各做一次，避免跨私聊投递。
