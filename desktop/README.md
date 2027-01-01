# Mac 会话显示

## 哪些功能需要改 Hermes

以下结论针对已做离线回放的上游基线 `4de55effa943`。升级时先用官方构建验证对应行为，再决定是否需要移植补丁。[上游源码](https://github.com/NousResearch/hermes-agent/commit/4de55effa9431cf7b7952f9548355fbcce4daf3a)

| 功能 | 实现位置 | 升级时怎样验收 |
| --- | --- | --- |
| 双向收发、本人身份、顺序与去重、公开发言、Markdown、图片、语音、视频、文件 | profile 内的桥接插件。网关、钉钉适配器、DWS 和 iOS 均沿用各自的安装 | 保留配对与投递账本。在同一会话核对发送者、附件、顺序和回复次数 |
| 新收到的 PDF 同条显示首页、点开原件 | v1.4 的网关插件生成 JPEG，把它和 PDF 放进一个原生附件区。Mac 原版已有图片显示和原文件打开能力 | 用下面的离线回放检查一条用户消息、一张首页和一个可打开的原件 |
| Mac 在机器人开口前先显示钉钉或飞书用户气泡 | 这版桌面仍需 `live-user-bubble.patch`。已开始的外部提交要插入原生记录，并与最终历史按提交 ID 合并。桌面 SDK 能观察事件，尚未公开这两个写入操作 | 打开会话观察一轮慢回复，再切走切回，确认用户气泡先出现且只出现一次。[桌面 SDK](https://github.com/NousResearch/hermes-agent/blob/4de55effa9431cf7b7952f9548355fbcce4daf3a/apps/docs/content/en/developer-guide/desktop-plugin-sdk.md) |
| 已收图文、音视频和文档 | 网关插件 `display.py` 按本人提交的回执还原配文和附件。Mac 实时气泡补丁把正在处理的附件放进独立的原生附件区，并给文件入口显示文件名 | 刚收到和重新打开时各查一次。配文保留用户输入的链接，图片和播放器各出现一次，PDF 仍能打开原件 |

读取历史时，两个 Hermes 会话接口均经过 `agent.history_commentary.project_history_commentary`。桥接在上游完成可见性过滤后，按 profile、会话、本人身份和提交 ID 读取同一条原始提交。升级后用已有图文检查这两个接口，底层聊天记录和模型输入继续保留原始媒体。

网关插件的其他运行时接入点也需要随 Hermes 升级复测。`file_hooks.py` 观察已认证的 `file.attach`，确认本人在 Hermes 选择过的文件。它也补足钉钉适配器对纯附件回调的提取。`corrections.py` 观察 `session_busy_controls.correct` 对桌面「打断」请求的接收结果。升级时还应检查会话提交和回执查询接口、数据库字段。安装器只写 profile 的插件目录。

## 升级前验证网关接口

以下命令从桥接仓库根目录执行，`hermes_src` 为准备好对应 PM 依赖的独立 Hermes 源码副本，使用绝对路径。先检查 Node 与 Python 的版本、依赖和工作目录。以下示例使用该基线的 Bash 激活脚本。测试使用模拟发送器，不需要登录真实私聊。

```bash
(
  set -eu
  bridge_repo=$PWD
  cd "$hermes_src"
  . ./scripts/_activation.sh
  bridge_env=$(hermes_compose_env "$PWD" sh)
  hermes_apply_env "$bridge_env"
  cd "$bridge_repo"
  PYTHONPATH="$bridge_repo:$hermes_src${PYTHONPATH:+:$PYTHONPATH}" python3 -B - <<'PY'
import os, tempfile, unittest
import hermes_bootstrap

with tempfile.TemporaryDirectory(prefix="bridge-tests-") as home:
    os.environ["HERMES_HOME"] = home
    suite = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(0 if result.wasSuccessful() and result.testsRun else 1)
PY
)
```

不要在 PM 定位依赖前把 `HERMES_HOME` 改成没有安装状态的空目录，否则可能提示 `no dependency environment is committed`。使用其他安装方式时，按该版本启动方式激活后，在桥接仓库执行 `python3 -B -m unittest discover -s tests -v`。核对实际跳过项。未装 `dingtalk-stream` 时不覆盖真实 SDK 的模拟 ACK，测试通过也不能证明长连接在线。

这次升级中，忙时纠正输入的测试需要模拟 `authority.sessions`、`authority.persistence`，并对齐 `steer_agent` 的 `client` 及 `steer` 的 `submission` 和 `ticket` 参数。新版读取打断目标时调用 `state_meta.get_many`。工具执行期间 redirect 可直接写入 `_buffer_steer`，回归要核对实际缓冲的 submission 与应答 ID 一致，并单测请求已结束时的拒绝。见[网关契约测试](../tests/test_gateway_contract.py)。保留权限、代次、拒绝和非本人路径的断言。不要仅因测试替身过时就修改桥接运行代码。

## 在未打补丁的桌面上回放 PDF

在独立 Hermes 副本启用匹配的 Python 和 Node 环境，并从源码根目录运行 `pnpm install --frozen-lockfile`。在桥接仓库根目录执行下列命令。脚本临时创建测试 profile 和唯一命名的测试文件，结束时清理。不会覆盖已有测试文件、安装补丁、启动网关或发送消息。

```sh
python3 -B desktop/replay.py "$hermes_src" --stock
```

[回放脚本](replay.py)使用合成的双页 PDF，也可用 `--pdf` 指定无敏感信息的测试件。它会挂载真实聊天组件，检查首页、旧格式和原文件入口。打开调用由测试拦截，按 SHA-256 核对所选文件。受密码保护或无法渲染的 PDF 保留原文件入口，不用作首页测试件。

## 提前显示钉钉和飞书用户气泡

优先用离线回放和已有记录。若用户明确同意用指定账号、私聊和条数进行新消息测试，打开对应 Mac 会话并观察一轮慢回复。Mac 聊天正文里用户气泡先出现即可。若同一条的用户气泡总要等到答完才出现，而网关已在首段回复前报告 `started`，检查桌面是否具备本补丁的行为。

`live-user-bubble.patch` 面向 NousResearch/hermes-agent 的 `4de55effa9431cf7b7952f9548355fbcce4daf3a`。补丁包含 UI 源码与回归测试。桌面只为当前会话已经开始的真人输入画气泡，切回会话或历史到达时按完整身份合并。输入 ID 中的冒号也保留。核对 `session.info.pending_submissions`、热恢复 `info.pending_submissions`、执行代次和提交 ID。排队、自动任务、隐藏或已过期的输入不得冒充本轮真人消息。[上游基线](https://github.com/NousResearch/hermes-agent/commit/4de55effa9431cf7b7952f9548355fbcce4daf3a)

### 本次官方能力对照

[官方排队消息修复](https://github.com/NousResearch/hermes-agent/commit/ec1a476d893e748d31ad9cddd71578491754caba)在 `message.start` 已给出正文时负责绘制普通排队气泡。先运行 `peer-user-prompt.test.tsx` 验证官方逻辑。在仅移入热恢复测试的原版上，钉钉和飞书仍不能在历史返回前显示外部输入，因此保留 `session.info` 和恢复快照补偿。若已有行的 `submissionIds` 包含完整提交 ID，复用该合并行，保留正文和持久化 ID。重复事件不新增气泡，同文不同 ID 仍分开。

桥接 1.9.2 先筛出附件行，再解析元数据，校验路由与回执来自同一平台，逐个处理异常回执。保留宿主过滤、身份与会话检查。执行 `tests/test_display_recovery.py` 的跨批次回归，确保损坏的记录保留原显示，相邻的两端附件仍能还原。

## 在独立源码副本验证

从桥接仓库根目录运行，只读检查会区分源码已有改动、整份补丁可以应用、源码需要人工比对三种状态。把 `hermes_src` 指向实际桌面源码的 Git 根目录。若新版已能提前显示气泡，直接沿用新版。

```sh
sh desktop/check-live-bubble.sh "$hermes_src"
```

- `present` 表示运行时改动能反向校验。测试文件允许有本地差异，仍需检查实际测试范围和正在运行的 App。
- `applicable` 表示可以完整应用、仅补入附件分行，或复用完全相同的 `external-text-prompt.ts`。这个新文件常常未被 Git 跟踪，普通 `git diff` 不包含它。备份时保留文件本体，生成新补丁时在独立副本中把它作为新增文件纳入补丁。
- `diverged` 表示目标已改动或上下文不再匹配。对照打包版、旧版原文件、定制和新上游判断是否仍需要修复。不要删除已有文件来强行应用。

只在确认缺失并已备份时，在独立副本执行以下两步。已有完整补丁时只需第二步。

```sh
sh desktop/check-live-bubble.sh --apply "$hermes_src"
python3 -B desktop/replay.py "$hermes_src"
```

完整回放确认 19 项必验行为。保留新版 `thread-signatures.ts` 的 WeakMap 缓存，用 JSON 编码不透明 ID 并由 `list.tsx` 对应解码。恢复会话时保留上游 `attachedTurnStartedAt`。

完整回放运行七组会话与列表测试，并开启 `BRIDGE_PDF_LIVE_ROW=1` 和 `BRIDGE_MEDIA_LAYOUT=1`。脚本读取 Vitest 的临时报告，逐项确认 12 个气泡用例和 7 个媒体用例通过。`--stock` 只要求 2 个原版 PDF 用例通过。若显示缺少、跳过或重命名的用例，先检查测试补丁、项目筛选和用例名称。升级改名时同步维护 [replay.py](replay.py) 的清单。

钉钉和飞书都要检查首句前显示、相同文字不同提交、重连去重、实时和历史两阶段的配文、图片、音视频与文件数量。补丁脚本只修改源码。安装和部署另行处理。

若上游已自行实现，检查器可能返回 `diverged`。可在副本移植测试并直接运行以下文件，保留 Vitest 的 ui 和 ui-node 两个项目。对照未打补丁的热恢复行为时，可先在干净副本仅移植 `use-session-actions.test.tsx` 中的 `paints a remote user on warm attach` 用例。验证历史请求尚未返回时，已开始的用户输入是否可见。缺少测试文件或没有匹配用例都不算通过。

```sh
(
  cd "$hermes_src/apps/desktop" || exit 1
  pnpm exec vitest run --maxWorkers=4 \
    src/app/session/hooks/use-message-stream/peer-user-prompt.test.tsx \
    src/app/session/hooks/use-message-stream/gateway-event/session-info.test.ts \
    src/app/session/hooks/use-session-actions.test.tsx \
    src/app/session/hooks/use-session-actions/transcript-provenance.test.ts \
    src/components/assistant-ui/thread/fork-marker.test.tsx \
    src/components/assistant-ui/thread/list.test.ts \
    src/components/assistant-ui/thread/response-group.test.tsx
)
```

部署时使用当前安装的构建和签名方式。若还有切换优化，先在同一副本完成联合测试，再构建一次。对照正在运行的应用路径、`Contents/Resources/install-stamp.json` 和实际打包的渲染器，验证 `liveAdmissionId`、提交去重与附件分行。安装助手只管理 profile 内的桥接，替换日常使用的桌面客户端是单独的部署动作。iOS 无需应用此补丁。[桌面开发文档](https://github.com/NousResearch/hermes-agent/blob/4de55effa9431cf7b7952f9548355fbcce4daf3a/apps/desktop/README.md) · [桌面构建文档](https://github.com/NousResearch/hermes-agent/blob/4de55effa9431cf7b7952f9548355fbcce4daf3a/apps/desktop/BUILDING.md) · [上游许可](LICENSE.hermes)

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
