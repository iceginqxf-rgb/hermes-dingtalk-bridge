# Mac 会话显示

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

若已收到钉钉文件，但气泡只显示很长的本机路径，可在同一上游基线应用 `incoming-attachments.patch`。它兼容旧记录中排在配文后面的附件，也识别刚收到的附件。桌面沿用原消息和本机保存的原件。这个补丁可以单独应用，也可以与提前显示气泡的补丁一起使用。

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
