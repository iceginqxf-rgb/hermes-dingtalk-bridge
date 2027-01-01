# 给安装 bot 的 SOP

把一个 Hermes Bot Chat 和本人在钉钉、飞书的机器人私聊连起来。每个 Hermes profile 单独安装、配对和验收。只需要钉钉时，跳过第 7 步。

| 当前状态 | 从这里开始 |
| --- | --- |
| 第一次安装 | 第 1 步。先用 Hermes 原生钉钉适配器配对，再切到独立的机器人收件程序 |
| 已有软链接，只更新插件 | 先按第 1 步确认所有共用仓库的 profile，再按[更新共享仓库](#更新共享仓库)操作 |
| 已有桥接，要升级或切换收件 | 从第 1 步的[升级前检查](#升级前检查)开始，保留配对和投递账本。升级完成后直接到第 8 步验收 |
| 同一应用还在服务群聊、其他人或定时任务 | 先列出现有用途。钉钉可继续使用 Stream，飞书可复用已有连接。不要直接关闭仍被其他业务使用的平台 |
| 只想检查运行状态 | 第 1 步和第 8 步的只读检查。无需登录新账号、发消息或重置绑定 |

**需要本人参与的环节**包括选择目标账号与私聊、确认自动同步范围、按平台提示扫码授权，以及首次配对时发送同一条口令。公开回复和附件会传入已配对的平台。未获明确授权时，让用户自己发验收消息。应用密钥、验证码、私聊标识和本机配置均留在本机。

## 1. 找准网关和 profile

在实际运行网关的 macOS 或 Linux 主机上，用服务所属的系统账号操作。安装助手使用 Python 3.9 或更新版本，插件运行在 Hermes 的 Python 环境。手机和桌面选中同一网关上的同一个 Bot Chat。长连接由网关主动建立，桥接无需新增公网端口。

把仓库放在网关账号能长期读取、只有可信维护者能修改的固定目录。共用一份源码的机器人只需检出一次。避免使用临时目录或随时会切换分支的开发副本。首次下载时运行以下命令。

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

### 升级前检查

**首次安装直接从第 2 步继续。** 已配对的实例先在当前仓库执行 `status`。显示「共享软链接（当前仓库）」时按[更新共享仓库](#更新共享仓库)操作。显示其他位置或失效时，先核对 `readlink "$bridge_home/plugins/dingtalk-bridge"` 和原安装记录。原来是独立目录的实例按以下顺序升级。

1. 记下当前收件连接、平台设置和同步范围。若飞书应用还在用 Hermes 接收群聊等其他业务，先保留现有部署并规划专用应用。不要用同一应用开启第二条连接。
2. 按[维护技能](../skills/hermes-im-bridge/SKILL.md#暂停升级和回退)暂停目标桥接并备份。只对提示「需迁移」的入口执行下表中的操作。已显示「机器人 Stream + DWS CLI」「Hermes Stream」或「飞书接入 Lark CLI」的入口沿用原绑定。

   | 旧配置 | 在网关的 Python 环境中操作 |
   | --- | --- |
   | 钉钉曾用 DWS 个人事件收件 | 确认旧监听已退出。专用机器人按[第 6 步](#6-钉钉机器人收件)检查依赖并执行 `python3 -B setup_bridge.py --home "$bridge_home" dingtalk robot`。原生共享应用按该节的原生回退说明操作 |
   | 飞书 `ingress=hermes` | 按[第 7 步](#7-可选接入飞书私聊)核对原工作区和命名 profile。停用该应用的原生连接后，执行 `python3 -B setup_bridge.py --home "$bridge_home" feishu --profile "$feishu_profile" --use-cli`。这个参数只用于迁移旧绑定 |

3. 再次运行 `status` 和 `python3 -B setup_bridge.py --home "$bridge_home" doctor`。检查通过后按[从独立目录迁移到软链接](#从独立目录迁移到软链接)替换插件，核对维护技能并启用。按第 6、7 步核对连接，逐个机器人验收。检查失败时恢复原安装和平台设置，保留最新投递记录。不要清空数据库或重新发配对口令。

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

本人授权需覆盖查询本人、机器人和指定单聊，按消息 ID 读取详情、历史、附件，上传并发送本人消息，查询发送回执。执行 `dws profile list` 复核企业和用户，记下完整账号名为 `account`。多账号环境保留当前默认账号。

## 4. 安装桥接和维护技能

### 首次安装

每个 profile 各执行一次。推荐使用 1.9.0 起提供的 `install --link`。它在 `$bridge_home/plugins/dingtalk-bridge` 建立指向当前仓库 `bridge/` 的绝对软链接。每个 profile 独立保存 `.env`、`state.db`、`plugin-data/dingtalk-bridge/`、附件和缓存。

```sh
python3 -B setup_bridge.py --home "$bridge_home" doctor
python3 -B setup_bridge.py --home "$bridge_home" install --link
python3 -B setup_bridge.py --home "$bridge_home" status
bridge_hermes config set plugins.entries.dingtalk-bridge.allow_gateway_injection true
bridge_hermes plugins enable dingtalk-bridge
```

`doctor` 检查数据库字段、DWS 程序和凭据配置。`status` 应显示「共享软链接（当前仓库）」。重复执行 `install --link` 会复用正确的链接，遇到独立目录、其他链接或失效链接时保留现场。会话提交权限让已配对的输入进入指定 Bot Chat。需要固定版本时，空安装位置可用不带 `--link` 的 `install` 安装独立副本。

### 从独立目录迁移到软链接

先完成[升级前检查](#升级前检查)，核对旧目录下的本地改动，保留原启用状态。旧版插件按源码真实路径寻找配对，请先确认目标仓库的 `bridge/plugin.yaml` 至少为 1.9.0。以下命令只处理已暂停且备份过数据的单个 profile。

```sh
bridge_plugin="${bridge_home:?先完成第 1 步}/plugins/dingtalk-bridge"
if [ -d "$bridge_plugin" ] && [ ! -L "$bridge_plugin" ] && [ -f "$bridge_plugin/plugin.yaml" ]; then
  mkdir -p "$bridge_home/backups" &&
  bridge_backup=$(mktemp -d "$bridge_home/backups/im-bridge.XXXXXXXX") &&
  mv "$bridge_plugin" "$bridge_backup/dingtalk-bridge" &&
  python3 -B setup_bridge.py --home "$bridge_home" install --link
fi
python3 -B setup_bridge.py --home "$bridge_home" status
```

记下 `$bridge_backup`。确认是当前仓库链接、配对仍在且接入方式正确，再为原本启用的实例运行 `bridge_hermes plugins enable dingtalk-bridge`。核实第 8 步后再迁移下一个。失败时保持暂停，只移走已核实的链接本身，把备份目录移回原位，再按原状态启用。保留现有账本和附件。

### 更新共享仓库

1. 列出指向同一 `bridge/` 的所有 profile，记录当前 `git rev-parse HEAD` 和原启用状态。先在独立检出目录审阅和测试目标版本，核对发布说明和各 profile 的 `status`。有旧收件配置时先按第 1 步迁移。
2. 等相关会话和投递空闲，按[维护技能](../skills/hermes-im-bridge/SKILL.md#暂停升级和回退)暂停相关桥接并分别备份。确认工作区干净后，只在固定仓库更新一次到已验证的提交。可以先 `git fetch origin`，再用 `git merge --ff-only "$verified_commit"`，其中 `verified_commit` 为已验证的提交号。
3. 对每个 profile 执行 `doctor` 和 `status`，逐个恢复原启用状态，确认新版已重载、连接和账本正常。无需重新安装、重新链接或配对。进程内的 Python 模块需要重载，子进程重启时会直接读取磁盘代码。
4. 共用仓库的所有链接会一起跟随版本变化。要回退整个仓库，先暂停相关实例，再切回记录的版本。只回退一个实例时，单独把该链接移到备份目录，用原版副本或独立检出的旧版恢复它。移动仓库时同时检查插件和技能链接。

### 共享维护技能

维护技能叫 `hermes-im-bridge`。将仓库放在网关账号能长期读取的固定位置。每个 Hermes profile 使用自己的技能目录，只把 `SKILL.md` 链接到同一份仓库文件。各自的 `references/` 留在本机，不提交到仓库。

按需在 `$bridge_home/skills/hermes-im-bridge/references/upgrade.local.md` 记录该实例的安装方式、上次验证的版本、私有备份路径及历史回执计数。先检查父目录的真实路径，避免沿目录软链接写进共享仓库。通用补丁和回放命令见[桌面升级指南](../desktop/README.md)。

**旧版迁移**。如已安装 `hermes-dingtalk-bridge` 技能，先备份并比对主文档，把私有改动留在本机附记。将旧技能目录改名为 `hermes-im-bridge`，把原 `SKILL.md` 移到技能目录之外，再执行下方命令。若新目录已存在或旧目录本身是软链接，先核对指向和附记，避免覆盖。更新其他技能中的调用名，仓库名、网关插件名和配对目录保持原样。

从仓库根目录为每个目标 profile 执行一次。只安装技能时可单独执行这一段。

```sh
skill_source="$(pwd -P)/skills/hermes-im-bridge/SKILL.md"
skill_dir="${bridge_home:?请先完成第 1 步}/skills/hermes-im-bridge"
if [ ! -f "$skill_source" ] || [ -L "$skill_dir" ]; then
  echo "请检查仓库路径和目标技能目录" >&2
elif [ -e "$skill_dir/SKILL.md" ] || [ -L "$skill_dir/SKILL.md" ]; then
  [ "$skill_dir/SKILL.md" -ef "$skill_source" ] || echo "目标已存在，请先核对原文件和本机附记" >&2
else
  mkdir -p "$skill_dir" && ln -s "$skill_source" "$skill_dir/SKILL.md"
fi
```

刷新技能列表，确认 `hermes-im-bridge` 只出现一次，能打开主文档和当前 profile 的附记。Hermes 可能记录源文件位于技能目录之外的提示，先核对实际链接目标。Codex 如需共用，在其技能目录下将 `hermes-im-bridge` **整个目录**链接到仓库的 `skills/hermes-im-bridge/`，以便发现技能。

只更新维护文档时，各入口会读到同一份文件，按需刷新技能列表。改动插件源码时按[更新共享仓库](#更新共享仓库)执行。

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

专用私聊推荐 `dingtalk robot`。同一应用只开一条机器人 Stream 连接。原生钉钉平台还要服务群聊、其他人或独立直投时，保留原生入口，跳到第 7 步。[接入方式对比](ARCHITECTURE.md#钉钉-cli-与飞书-cli-的区别)

1. 核对 DWS 本人登录、`dws api --help`、机器人凭据和原有定时任务投递目标。在网关实际使用的 Python 环境运行以下命令。`--check` 只检查依赖。缺少 `dingtalk-stream` 时检查第 2 步的适配器安装和当前 Python 环境。

   ```sh
   python3 -B bridge/robot_stream.py --check
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

2. 等会话和投递队列空闲，暂停目标桥接。记录原生平台设置，将目标 profile 的 `platforms.dingtalk.enabled` 设为 `false`，让网关应用设置并确认原连接退出。保留应用凭据、桥接的会话提交权限和其他平台配置。切换期间暂停发消息。
3. 保存收件方式。安装助手会核对本人、组织、应用、私聊和历史读取权限。首次启用会记录起点。旧个人监听迁移时保留原起点和游标。

   ```sh
   python3 -B setup_bridge.py --home "$bridge_home" dingtalk robot
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

4. 升级中的实例先完成[升级前检查](#升级前检查)的第 3 项。安装就绪后，用 `bridge_hermes plugins enable dingtalk-bridge` 启用目标桥接。核对这个 profile 只有一个 `robot_stream.py`，日志出现 `DingTalk robot Stream ready`，历史补查时间持续更新。第 8 步验收时确认实时消息来源为 `robot`。

**回退到钉钉原生收件**时，先暂停目标桥接，确认 `robot_stream.py` 已退出。执行 `python3 -B setup_bridge.py --home "$bridge_home" dingtalk native`，恢复原平台设置并确认原生 Stream 已连接，再启用桥接。保留最新账本、其他机器人的进程和定时任务。

## 7. 可选接入飞书私聊

先确认本人同意把同一 Bot Chat 的新输入、公开回复和已启用的附件同步到飞书私聊。飞书使用独立应用、独立的 Lark CLI profile 和本人授权。

1. 在[飞书开放平台](https://open.feishu.cn/app)创建或复用企业自建应用。启用机器人，设置可见范围。应用身份配置 `im:message:send_as_bot`、`im:message.p2p_msg:readonly`、`im:resource`。如需 🤔，加 `im:message.reactions:write_only`。在「事件与回调」选择长连接并订阅 `im.message.receive_v1`，按平台提示完成连接检查和发布。[发送消息](https://open.feishu.cn/document/server-docs/im-v1/message/create) · [表情回复](https://open.feishu.cn/document/server-docs/im-v1/message-reaction/create)
2. 在网关系统账号下按[官方 Lark CLI 文档](https://github.com/larksuite/cli)安装 `lark-cli`，为该应用配置命名 profile。通过 CLI 的安全输入方式提供应用密钥。本人在客户端打开一次与该机器人的私聊。开通下列用户权限后完成授权。本人发消息需同时具备 `im:message` 和 `im:message.send_as_user`。

   ```sh
   feishu_profile=example-bridge    # 换成已配置的 Lark CLI profile
   lark-cli --profile "$feishu_profile" auth login --scope "im:chat:read im:message im:message.send_as_user im:message.p2p_msg:get_as_user im:resource"
   lark-cli --profile "$feishu_profile" auth status --verify
   ```

3. 核对两种身份可用，确认同一应用没有其他收件连接。在授权时的 CLI 工作区执行以下命令。已有旧绑定按[升级前检查](#升级前检查)迁移。

   ```sh
   python3 -B setup_bridge.py --home "$bridge_home" feishu --profile "$feishu_profile"
   python3 -B setup_bridge.py --home "$bridge_home" status
   ```

4. 重载目标桥接。在原工作区运行 `lark-cli --profile "$feishu_profile" event status --current --json`，检查该应用有一个以机器人身份运行的 `im.message.receive_v1` 消费者。网关保持在线即可，桌面飞书可以关闭。

## 8. 验收与交付

先执行 `python3 -B setup_bridge.py --home "$bridge_home" status`。这里显示磁盘安装方式、保存的接入方式和账本状态。重载后在网关日志核对 `DingTalk bridge registered` 的版本与 `mode=link` 或 `mode=copy`，再核对第 6、7 步的消费者和最近补查。只有得到明确的账号、对象和条数授权时，安装 bot 才代发测试消息。

| 检查 | 通过标准 |
| --- | --- |
| 每个已接入的私聊分别发一句不同的文字 | 对应用户气泡先于机器人首句出现，另一私聊由本人身份同步。等待一次补查、重开会话后仍只触发一轮 |
| 核实钉钉机器人收件 | `robot` 模式下新消息的 `dws_in.source` 应为 `robot`。用该消息 ID 核对 `deferred.delivered=1` 和一次会话提交。若持续只看到 `history`，说明靠补查收到，需要排查实时连接 |
| 从 Hermes 桌面或手机发一句文字 | 各私聊显示本人头像。机器人署名正确，短句用普通气泡，带格式的回复保留 Markdown |
| 进度和表情 | 只同步配置允许的公开发言。钉钉桥接的 🤔 说明桥接已接收，飞书的 🤔 通常等到这条消息实际开始处理 |
| 每个方向试一张带配文的非私人图片 | 检查图片和正文各一份，用户写的链接保留。机器人回图用独立一行 `MEDIA:/完整路径/文件名`，含空格时给路径加双引号 |
| 已开通音频、视频或文件 | 以每个发送身份核对附件数量、可播放性和下载文件。两页 PDF 应在同一条消息里显示首页缩略图并能打开完整原件 |
| 桌面气泡或附件排版异常 | 先用[维护技能](../skills/hermes-im-bridge/SKILL.md)核对网关已开始的提交，再检查[Mac 补丁与离线回放](../desktop/README.md)。只在确认需要时改动桌面构建 |

交付时列清已验证的入口和客户端、尚未实测的步骤，以及仍在使用的原生平台。多机器人按不同 profile 各做一次，避免跨私聊投递。
