# Mac 会话显示

## 哪些功能需要改 Hermes

以下结论针对已验收的上游基线 `84447581ed38`。升级时先用官方构建验证对应行为，再决定是否需要移植补丁。[上游源码](https://github.com/NousResearch/hermes-agent/commit/84447581ed38b4d56e388ec1ce6783aac09ab88c)

| 功能 | 实现位置 | 升级时怎样验收 |
| --- | --- | --- |
| 双向收发、本人身份、顺序与去重、公开发言、Markdown、图片、语音、视频、文件 | profile 内的桥接插件。网关、钉钉适配器、DWS 和 iOS 均沿用各自的安装 | 保留配对与投递账本。在同一会话核对发送者、附件、顺序和回复次数 |
| 新收到的 PDF 同条显示首页、点开原件 | v1.4 的网关插件生成 JPEG，把它和 PDF 放进一个原生附件区。Mac 原版已有图片显示和原文件打开能力 | 用下面的离线回放检查一条用户消息、一张首页和一个可打开的原件 |
| Mac 在机器人开口前先显示钉钉用户气泡 | 这版桌面仍需 `live-user-bubble.patch`。已开始的外部提交要插入原生记录，并与最终历史按提交 ID 合并。桌面 SDK 能观察事件，尚未公开这两个写入操作 | 打开会话观察一轮慢回复，再切走切回，确认用户气泡先出现且只出现一次。[桌面 SDK](https://github.com/NousResearch/hermes-agent/blob/84447581ed38b4d56e388ec1ce6783aac09ab88c/apps/docs/content/en/developer-guide/desktop-plugin-sdk.md) |
| 旧格式记录的附件行、文档的 Mac 右侧预览卡 | `incoming-attachments.patch` 是可选兼容补丁。旧记录把附件放在配文后面。原版打开新 PDF 时，本地交给系统查看器，远端走已认证的文件下载。当前 SDK 没有替换历史用户附件行的接口 | 需要保留这些旧记录的排版或右侧栏体验时再验收。对已装补丁的客户端，文件卡和首页可以同条显示 |

网关插件有两个需要随 Hermes 升级复测的运行时接入点。`file_hooks.py` 观察已认证的 `file.attach`，确认本人在 Hermes 选择过的文件。它也补足钉钉适配器对纯附件回调的提取。升级时还应检查会话提交和回执查询接口、数据库字段。安装器只写 profile 的插件目录。

## 在未打补丁的桌面上回放 PDF

准备已安装依赖的**独立 Hermes 源码副本**，并启用其 Python 和 Node 环境。`hermes_src` 指向该副本，以下命令从桥接仓库根目录运行。离线回放使用临时 profile，不需要钉钉账号。默认测试 PDF 有两页，可在生成时加 `--pdf /path/to/test.pdf` 换成本机测试件。

```sh
bridge_repo=$PWD
probe_dir=$(mktemp -d)
export BRIDGE_PDF_PROBE=$(PYTHONPATH="$bridge_repo:$hermes_src:${PYTHONPATH:-}" python3 desktop/pdf_probe.py "$probe_dir")
cp desktop/pdf-message.test.tsx "$hermes_src/apps/desktop/src/components/assistant-ui/thread/bridge-pdf-probe.test.tsx"
cd "$hermes_src/apps/desktop"
node node_modules/vitest/vitest.mjs run --project ui src/components/assistant-ui/thread/bridge-pdf-probe.test.tsx
```

测试使用原版聊天组件渲染桥接实际生成的消息，点击同条消息内的 PDF 入口，核对交给系统打开的原件 SHA-256。验证带两份兼容补丁的构建时，可给同一命令设置 `BRIDGE_PDF_LIVE_ROW=1`，同时检查本轮开始时的气泡和重开后的记录。需要密码或无法渲染的 PDF 保留文件入口。v1.4 为升级后收到的 PDF 生成首页，已有聊天记录按原样读取。

## 提前显示钉钉用户气泡

先用已安装的 Mac 客户端验收。打开目标会话，在钉钉发一句话，请机器人等几秒再回复。Mac 聊天正文里用户气泡先出现即可。若同一条的用户气泡总要等到答完才出现，而网关已在首段回复前报告 `started`，检查桌面是否具备本补丁的行为。

`live-user-bubble.patch` 面向 NousResearch/hermes-agent 的 `84447581ed38b4d56e388ec1ce6783aac09ab88c`。补丁包含 UI 源码与回归测试。桌面只为当前会话已经开始的真人输入画气泡，切回会话或历史到达时按完整身份合并；输入 ID 中的冒号也保留。[上游基线](https://github.com/NousResearch/hermes-agent/commit/84447581ed38b4d56e388ec1ce6783aac09ab88c)

## 在独立源码副本验证

从**本桥接仓库的根目录**运行。以下命令会准备一个新的上游副本，在其中应用补丁。

```sh
bridge_patch="$PWD/desktop/live-user-bubble.patch"
bridge_src=$(mktemp -d)
git clone --filter=blob:none https://github.com/NousResearch/hermes-agent.git "$bridge_src/hermes"
cd "$bridge_src/hermes"
git checkout --detach 84447581ed38b4d56e388ec1ce6783aac09ab88c
git apply --check "$bridge_patch"
git apply "$bridge_patch"
```

如在其他 Hermes 版本上评估，先检查 `git apply --reverse --check "$bridge_patch"` 是否表明已经包含该补丁；文件有演进时，以实际气泡验收和回归用例判定。正向检查失败时应对照变化移植。安装在其他电脑上的打包版，需要支持这一行为的构建才能显示同样效果。

使用该提交要求的 Node.js 和 pnpm，从 Hermes 源码根目录运行以下测试。

```sh
pnpm install --frozen-lockfile
cd apps/desktop
pnpm exec vitest run \
  src/app/session/hooks/use-message-stream/gateway-event/session-info.test.ts \
  src/app/session/hooks/use-session-actions.test.tsx \
  src/app/session/hooks/use-session-actions/transcript-provenance.test.ts \
  src/components/assistant-ui/thread/fork-marker.test.tsx \
  src/components/assistant-ui/thread/list.test.ts \
  src/components/assistant-ui/thread/response-group.test.tsx
```

可在 `apps/desktop` 运行 `pnpm run dev` 启动修改后的客户端验收。装成 Mac 应用时按对应上游版本的构建与签名方式部署，例如源码打包使用 `pnpm run dist:mac`。安装助手只管理 profile 内的桥接，替换日常使用的桌面客户端是单独的部署动作。iOS 无需应用此补丁。[桌面开发文档](https://github.com/NousResearch/hermes-agent/blob/84447581ed38b4d56e388ec1ce6783aac09ab88c/apps/desktop/README.md) · [桌面构建文档](https://github.com/NousResearch/hermes-agent/blob/84447581ed38b4d56e388ec1ce6783aac09ab88c/apps/desktop/BUILDING.md) · [上游许可](LICENSE.hermes)

## 钉钉附件在会话中的显示

若旧记录中的附件只显示很长的本机路径，或希望文档在 Mac 右侧栏打开，可在同一上游基线应用 `incoming-attachments.patch`。它兼容排在配文后面的附件，也识别刚收到的附件。桌面沿用原消息和本机保存的原件。这个补丁可以单独应用，也可以与提前显示气泡的补丁一起使用。

从**桥接仓库根目录**执行。将 `hermes_src` 设为准备构建的 Hermes 源码目录。

```sh
attachment_patch="$PWD/desktop/incoming-attachments.patch"
git -C "$hermes_src" apply --check "$attachment_patch"
git -C "$hermes_src" apply "$attachment_patch"
cd "$hermes_src/apps/desktop"
pnpm exec vitest run src/lib/dingtalk-attachments.test.ts \
  src/components/assistant-ui/thread/dingtalk-attachments.test.tsx \
  src/components/assistant-ui/directive-attachment-media.test.tsx \
  src/components/chat/preview-attachment.test.tsx
```

构建并启动修改后的桌面客户端，重新进入原来出现长路径的 Bot Chat。点原音频的播放键，检查进度是否前进。点原视频的播放键，检查画面。最后在 PDF 文件名旁点「打开预览」，核对文档内容。原文件可读时，三项都可以用已有消息完成。
