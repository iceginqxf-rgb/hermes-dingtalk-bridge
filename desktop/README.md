# Mac 会话显示

## 哪些功能需要改 Hermes

以下结论针对已做离线回放的上游基线 `1ff481fcaad0`。升级时先用官方构建验证对应行为，再决定是否需要移植补丁。[上游源码](https://github.com/NousResearch/hermes-agent/commit/1ff481fcaad098983aca57b61aa7f836be0a3b55)

| 功能 | 实现位置 | 升级时怎样验收 |
| --- | --- | --- |
| 双向收发、本人身份、顺序与去重、公开发言、Markdown、图片、语音、视频、文件 | profile 内的桥接插件。网关、钉钉适配器、DWS 和 iOS 均沿用各自的安装 | 保留配对与投递账本。在同一会话核对发送者、附件、顺序和回复次数 |
| 新收到的 PDF 同条显示首页、点开原件 | v1.4 的网关插件生成 JPEG，把它和 PDF 放进一个原生附件区。Mac 原版已有图片显示和原文件打开能力 | 用下面的离线回放检查一条用户消息、一张首页和一个可打开的原件 |
| Mac 在机器人开口前先显示钉钉或飞书用户气泡 | 这版桌面仍需 `live-user-bubble.patch`。已开始的外部提交要插入原生记录，并与最终历史按提交 ID 合并。桌面 SDK 能观察事件，尚未公开这两个写入操作 | 打开会话观察一轮慢回复，再切走切回，确认用户气泡先出现且只出现一次。[桌面 SDK](https://github.com/NousResearch/hermes-agent/blob/1ff481fcaad098983aca57b61aa7f836be0a3b55/apps/docs/content/en/developer-guide/desktop-plugin-sdk.md) |
| 已收图文、音视频和文档 | 网关插件 `display.py` 按本人提交的回执还原配文和附件。Mac 实时气泡补丁把正在处理的附件放进独立的原生附件区，并给文件入口显示文件名 | 刚收到和重新打开时各查一次。配文保留用户输入的链接，图片和播放器各出现一次，PDF 仍能打开原件 |

读取历史时，两个 Hermes 会话接口均经过 `agent.history_commentary.project_history_commentary`。桥接在上游完成可见性过滤后，按 profile、会话、本人身份和提交 ID 读取同一条原始提交。升级后用已有图文检查这两个接口，底层聊天记录和模型输入继续保留原始媒体。

网关插件的其他运行时接入点也需要随 Hermes 升级复测。`file_hooks.py` 观察已认证的 `file.attach`，确认本人在 Hermes 选择过的文件。它也补足钉钉适配器对纯附件回调的提取。`corrections.py` 观察 `session_busy_controls.correct` 对桌面「打断」请求的接收结果。升级时还应检查会话提交和回执查询接口、数据库字段。安装器只写 profile 的插件目录。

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

测试挂载 Hermes 聊天组件，点击同条消息的文件入口，用 SHA-256 核对系统打开的完整 PDF。它也回放配文在前的旧格式，确认旧文件仍可打开。在支持实时用户气泡的桌面上设置 `BRIDGE_PDF_LIVE_ROW=1`，还能回放正在处理时的气泡。安装含附件分行的 Mac 补丁后，再加 `BRIDGE_MEDIA_LAYOUT=1`。测试会在两个来源和两个阶段分别挂载图片、音频、视频与文件，验证原文、附件数量和原件打开行为。v1.4 起为新收到的 PDF 生成首页。受密码保护或无法渲染的 PDF 保留原文件入口。

## 提前显示钉钉和飞书用户气泡

先用已安装的 Mac 客户端验收。打开目标会话，在已配对的钉钉或飞书私聊发一句话，请机器人等几秒再回复。Mac 聊天正文里用户气泡先出现即可。若同一条的用户气泡总要等到答完才出现，而网关已在首段回复前报告 `started`，检查桌面是否具备本补丁的行为。

`live-user-bubble.patch` 面向 NousResearch/hermes-agent 的 `1ff481fcaad098983aca57b61aa7f836be0a3b55`。补丁包含 UI 源码与回归测试。桌面只为当前会话已经开始的真人输入画气泡，切回会话或历史到达时按完整身份合并。输入 ID 中的冒号也保留。[上游基线](https://github.com/NousResearch/hermes-agent/commit/1ff481fcaad098983aca57b61aa7f836be0a3b55)

## 在独立源码副本验证

从桥接仓库根目录运行，只读检查会区分源码已有改动、整份补丁可以应用、源码需要人工比对三种状态。把 `hermes_src` 指向实际桌面源码的 Git 根目录。若新版已能提前显示气泡，直接沿用新版。

```sh
sh desktop/check-live-bubble.sh "$hermes_src"
```

如果确认有延迟、检查返回 `applicable`，用 `sh desktop/check-live-bubble.sh --apply "$hermes_src"` 恢复补丁。脚本先检查所有运行时代码，即使本地测试有其他改动也能认出完整的气泡修复。只有整份源码和测试都能干净应用时才会写入。`diverged` 表示需要先对照当前上游实现；`present` 时可以直接测试，若运行的是旧构建，再重建该客户端。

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

可在 `apps/desktop` 运行 `pnpm run dev` 启动修改后的客户端验收。装成 Mac 应用时按对应上游版本的构建与签名方式部署，例如源码打包使用 `pnpm run dist:mac`。安装助手只管理 profile 内的桥接，替换日常使用的桌面客户端是单独的部署动作。iOS 无需应用此补丁。[桌面开发文档](https://github.com/NousResearch/hermes-agent/blob/1ff481fcaad098983aca57b61aa7f836be0a3b55/apps/desktop/README.md) · [桌面构建文档](https://github.com/NousResearch/hermes-agent/blob/1ff481fcaad098983aca57b61aa7f836be0a3b55/apps/desktop/BUILDING.md) · [上游许可](LICENSE.hermes)

## 已经安装过旧附件补丁

仅对曾启用额外右侧文档预览的旧源码构建，需要撤回那份改动。干净上游和使用原生附件区的客户端可直接验收 PDF。在桥接仓库根目录取出历史版本的补丁，反向检查通过后撤回。若检查失败，先核对当前源码是否已经使用上游的附件组件。

```sh
(
  set -e
  retired_patch=$(mktemp)
  trap 'rm -f "$retired_patch"' EXIT
  git show db262a18a470252346f2198230b64937db48745e:desktop/incoming-attachments.patch > "$retired_patch"
  git -C "$hermes_src" apply --reverse --check "$retired_patch"
  git -C "$hermes_src" apply --reverse "$retired_patch"
)
```

按该安装原有方式重建桌面并重新打开。桥接仍从原记录读取文件，已保存的会话和附件可以继续使用。
