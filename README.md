# Hermes × 钉钉原生私聊

在钉钉里直接给自己的机器人发消息，Hermes 桌面和 iOS 可以接着聊同一个 Bot Chat。从 Hermes 发的文字、图片和图文在钉钉显示为**你本人发送**。机器人的公开进度和最终答复用钉钉原生 Markdown 展示。整个流程用已有的聊天框。

## 把这一句发给你的 bot

> 请按 https://github.com/iceginqxf-rgb/hermes-dingtalk-bridge/blob/main/docs/INSTALL.md ，把我选的 Hermes Bot Chat 和我自己的钉钉机器人私聊连起来。我同意配对后把我在这个会话新发的文字和主动附上的图片用我的钉钉身份自动同步到该机器人。先检查我已有的配置，需要我选账号、扫码或发配对口令时再叫我，最后带我做一次双向验收。

**已有钉钉机器人**可以复用。第一次接入的人需要用钉钉确认机器人应用授权和 DWS 本人授权，再把同一句一次性口令分别发到两个聊天框。企业限制应用时由有对应权限的管理员开通。其他安装、查 ID、写配置和检查回执的工作交给 bot。[逐步安装 SOP](docs/INSTALL.md)

| 你做的事 | 对端看到的内容 |
| --- | --- |
| 在钉钉私聊发文字 | 指定 Bot Chat 内的用户气泡，开头带 `[钉钉]`。支持实时显示的客户端在本轮开始时就能看到 |
| 在 Hermes 桌面或 iOS 发文字 | 钉钉里你自己发出的气泡，同一个 bot 只应处理一轮 |
| 从任一端发图片，可带配文 | 对端收到可打开的图片。Hermes 给模型传入图片附件，钉钉把图和配文放在同一条本人消息里 |
| 机器人工作并回答 | 按显示设置同步公开发言，再发最终答复。标题、列表和表格的实际效果随钉钉客户端而异 |

此版面向**一个 Hermes profile、一个 Bot Chat、一个钉钉账号和一对一机器人私聊**。图片支持 PNG、JPEG、GIF、WebP，发往钉钉时每张上限为 10 MiB。其他附件、群聊和历史导入暂未接入。并发发送时，钉钉会先画出你刚发送的本地气泡，两个客户端的瞬时顺序可能有差异。[技术方案与投递边界](docs/ARCHITECTURE.md)

## 兼容和维护

- 网关侧已验证的 Hermes 源码基线为 `84447581ed38`，DWS 为 `1.0.68`。安装助手支持 macOS 和 Linux 网关。手机使用已有的 Hermes 连接。[Hermes 上游版本](https://github.com/NousResearch/hermes-agent/commit/84447581ed38b4d56e388ec1ce6783aac09ab88c)
- Mac 若已有即时气泡，直接使用。若用户文字总等到答完才一起出现，仓库附有针对该上游基线的桌面补丁和验证步骤。[桌面补丁](desktop/README.md)
- 日常排障、升级和卸载可直接交给维护 bot。[维护技能](skills/hermes-dingtalk-bridge/SKILL.md)

仓库包含安装助手、运行时桥接源码、技术方案和操作手册。桥接源码与文档采用 [MIT 许可](LICENSE)。桌面补丁保留 [Hermes 上游许可](desktop/LICENSE.hermes)。
