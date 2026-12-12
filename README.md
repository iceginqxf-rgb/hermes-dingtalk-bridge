# Hermes × 钉钉 × 飞书

让 Hermes 桌面、iOS、钉钉和飞书共用一个 Bot Chat。出门时在私聊里继续提问，回到电脑上能看到同一段会话。你发的话按本人身份同步，机器人用自己的身份回复。只用钉钉也可以。

## 把这段话发给你的安装助手

> 请按 https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/docs/INSTALL.md 帮我接入一个 Hermes Bot Chat。先和我确认要绑定的账号、机器人私聊，以及允许同步的文字和附件。复用已有配置，专用私聊优先让钉钉和飞书都用机器人身份收消息。需要我扫码、授权或发送配对口令时再叫我。保留其他会话和定时任务，装好维护技能后带我逐端验收。

[安装和迁移 SOP](docs/INSTALL.md) · [技术方案](docs/ARCHITECTURE.md) · [升级和排障技能](skills/hermes-dingtalk-bridge/SKILL.md) · [Mac 显示补丁](desktop/README.md)

## 接入方式

一套桥接代码服务多个机器人。每个 Hermes profile 各自绑定一个 Bot Chat、一个钉钉机器人私聊和可选的一个飞书机器人私聊。每份绑定独立保存账号、同步起点和投递回执。桌面与手机沿用已有的 Hermes 连接，网关负责持续在线。

| 平台 | 首次设置 | 专用私聊的日常收发 |
| --- | --- | --- |
| [钉钉](docs/INSTALL.md#6-钉钉机器人收件) | 启用机器人 Stream，授权 DWS 本人账号，在 Hermes 和钉钉各发一次口令 | 独立收件程序通过机器人 Stream 接收私聊。DWS CLI 负责本人消息、历史补查、附件、机器人回复和表情 |
| [飞书](docs/INSTALL.md#7-可选接入飞书私聊) | 配置飞书自建应用、机器人事件和 Lark CLI 本人授权 | Lark CLI 用机器人身份接收事件，按本人或机器人身份发送 |

两端都由机器人收件，桥接只把配对的本人私聊交给 Hermes。钉钉的 `robot` 模式无需订阅本人发送的事件，仍需保留 DWS 登录。升级不会自动改动现有入口。应用还服务群聊等业务时，请保留原生适配器。[两种 CLI 的身份与补查机制](docs/ARCHITECTURE.md#钉钉-cli-与飞书-cli-的区别)

## 使用效果

| 操作 | 结果 |
| --- | --- |
| 在钉钉或飞书私聊输入 | 对应 Bot Chat 显示 `[钉钉]` 或 `[飞书]`。另一已绑定私聊以本人身份同步。支持实时气泡的客户端在这轮开始时显示输入 |
| 从 Hermes 桌面或 iOS 发消息 | 私聊里看到本人头像。回声按消息 ID 去重，同一条只交给机器人一次 |
| 发送图片、语音、视频或文件 | 保留配文和原件入口。兼容音视频可直接播放，PDF 在同一条 Hermes 消息内附首页缩略图，点击文件可打开原件 |
| 机器人开始处理和回复 | 可用表情提示进度。按配置同步公开发言和最终答复，支持机器人发图和文件。钉钉普通文字用原生气泡，格式化内容用 Markdown |

只同步配对生效后的新消息。图片支持 PNG、JPEG、GIF、WebP，发往钉钉时每张上限为 10 MiB。语音、视频和通用文件需单独开启，单件最多 20 MiB。各平台和客户端的播放、排版及附件限制可能不同。各已接入平台会保存投递成功的附件，网关也会保存收到的原件。

## 兼容和维护

- 安装助手支持 macOS 和 Linux 网关。当前桥接版本 `1.7.0` 在 [Hermes `1ff481fcaad0`](https://github.com/NousResearch/hermes-agent/commit/1ff481fcaad098983aca57b61aa7f836be0a3b55) 上做过离线回归。已核对 DWS `1.0.72`、Lark CLI `1.0.101` 和钉钉 Stream SDK `0.24.3`。
- 收发与 PDF 预览在网关插件中完成。Mac 实时气泡及附件分行共用一份可选补丁。升级后先看新版表现，有需要再按[桌面维护说明](desktop/README.md)处理。iOS 无需打补丁。
- 遇到延迟或重复时，可以直接告诉 bot「用 hermes-dingtalk-bridge 维护技能检查这个会话的收件、补查和去重」。先查看已有回执，代发实测消息需另行授权。

桥接源码与文档采用 [MIT 许可](LICENSE)。桌面补丁保留 [Hermes 上游许可](desktop/LICENSE.hermes)。
