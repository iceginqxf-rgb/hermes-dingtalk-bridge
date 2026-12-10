# 技术方案

Hermes 的一个 Bot Chat 持有完整会话。桌面和 iOS 使用该会话已有的网关连接。桥接把一对一钉钉聊天接到同一会话，并在出站时区分两个身份。安装者管理自己的网关、DWS 授权和机器人凭据，仓库作者无需托管任何服务。

```mermaid
flowchart LR
    UI["Hermes 桌面 / iOS"] <--> H["同一个 Bot Chat 与网关"]
    D["钉钉原生私聊"] -->|Stream 回调| I["身份核对与入站账本"]
    I -->|以会话所有者提交| H
    H -->|用户输入 / 公开发言 / 最终答复| Q["SQLite 出站队列"]
    Q -->|用户输入| U["DWS 本人授权"]
    Q -->|助理发言| B["机器人应用授权"]
    U --> D
    B --> D
```

## 两个身份怎样绑定

`setup_bridge.py pair` 从 `dws profile list` 选择企业账号，用 `chat bot find` 和 `chat +conversation-info` 确认机器人与一对一会话。钉钉应用的凭据属于特定 Hermes profile。一个随机口令在 15 分钟内验证两个独立的事实。

- 钉钉回调具有选中的私聊 ID、员工身份和 RobotCode。回调提供组织 ID 时也要匹配。原适配器的允许用户规则仍然生效。
- 在该 profile 的本地 Bot Chat 里，有真人从桌面、手机或 Web 客户端提交了相同口令。绑定保存该次提交的 principal、会话 ID 和路由。同名会话、隐藏输入或机器人生成的口令都不能代替此证明。

`finish` 在同一份数据库读快照中记下新输入与公开发言的起始游标。初次安装从这里向前工作。`personal.json`、短期配对文件和 `delivery.sqlite` 在网关本地，DWS 登录仍由 DWS 自己管理。

## 钉钉文字怎样先于回复上屏

1. Hermes Labs 的 `dingtalk` 适配器收到 Stream 消息，桥接的 `pre_gateway_dispatch` 只接管绑定私聊里的普通文字。先把回调 ID 记入 `deferred`，然后跳过原适配器的那次模型调度。
2. 发送器核实消息是否由自己通过 DWS 镜像产生。真正的钉钉输入会以已绑定用户的 `SessionActor` 调用网关 `authority.submit`。消息进入目标 `SessionRef`，`intent=queue`，来源名为 `dingtalk`，正文带 `[钉钉]`。稳定的请求 ID 包含钉钉消息 ID，重启重试能识别同一提交。
3. 网关通过正常会话事件告诉客户端此轮已经开始。对应的桌面补丁读取 `session.info` 中当前执行代次的 `started` 用户提交，先创建用户气泡。首段助手输出和最终入库的历史按输入身份接上。离开再打开同一会话时，恢复逻辑沿用提交 ID，同样内容的两条独立输入仍然是两条。
4. 前一轮还在工作时，新输入可能先处于 `queued`。桌面在轮到它时显示实时气泡。iOS 使用它自己的客户端实现，桥接无需安装手机端代码。各端实际表现按设备验收。[桌面实现与验证](../desktop/README.md)

## 用户本人怎样发到钉钉

`PersonalMirror` 从 `state.db.session_admissions` 读取目标用户在目标会话的可见文本，不用等待模型答完。序号在 `delivery.sqlite` 持久化。同一网关上的多个发送器通过文件锁保证同一时刻只有一个实际投递。队列收到回调时会唤醒，空闲时约每 650 毫秒检查一次；外部网络和排队时间另计。

用户出站调用 `dws chat +messages-send --as user`。每项从本地提交 ID 和分段位置派生稳定幂等键。DWS 返回 `openTaskId` 后，桥接查询该任务的发送状态，核对 `openConversationId` 和 `openMessageId`。钉钉回调早于回执时暂存，拿到回执后只消耗远端 ID 相同的那一条。因此两端同时发送相同文字仍能区分来源。

## 助手公开发言和 Markdown

`on_interim_message` 唤醒读取器，由 `speech.py` 以存储的显示顺序选择公共 commentary，以及工具调用旁单独发表的可见文字。它遵守 `display.interim_assistant_messages` 和 `display.show_commentary`，跳过隐藏内容、工具参数、命令输出和推理字段。是否发布中途发言还取决于模型和 Hermes 实际提交了哪些公开内容。

`post_llm_call` 将同一轮已落库的中间段先入队，最终答复随后入队。机器人用应用凭据向已配对员工发送 `sampleMarkdown`。长文按 UTF-8 大小和 Markdown 结构分块，尽量保留表头和代码围栏。钉钉客户端负责最终排版。[机器人发送 API](https://open.dingtalk.com/document/development/chatbots-send-one-on-one-chat-messages-in-batches)

## 投递和故障边界

| 情况 | 行为 |
| --- | --- |
| 网关重启或相同回调到达两次 | 本地账本恢复未完成输入，已知回执按 ID 去重。两个用户自己发出的同文消息分别投递 |
| 用户发送结果暂不明确 | 有任务 ID 时只轮询同一任务。首次回执丢失时在本地限定窗口内沿用原幂等键。过期、会话不符或明确被拒时留下可排查的状态 |
| 机器人发送失败或进程在发送中退出 | 接口缺少与个人通道同等的幂等条件，留下 `bot-unknown` 或 `bot-in-flight`。核实钉钉实收情况后人工决定是否补发 |
| 回合结束钩子尚未写入账本就中断 | 最终答复可能只存在于 Hermes 历史。维护者可以核对两端后补发 |
| 两端同时发送 | 桥接按自己的出站序号处理；钉钉已经本地显示的用户气泡无法重新插排，因此瞬时显示顺序可能不同 |
| 图片、音频、文件、群消息 | 附件本身不经这条文字桥接搬运；钉钉侧由原适配器处理。绑定的 Bot Chat 此后产生的公开助手答复仍属于该会话的输出 |

这些约束决定现场验收要同时观察身份、顺序和回执。只看一次接口成功，无法推断每台设备都已显示。[可执行维护步骤](../skills/hermes-dingtalk-bridge/SKILL.md)
