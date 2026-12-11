#!/bin/sh
# Run from a bridge checkout. With --apply Git applies the complete patch atomically.
set -eu

mode=check
if [ "${1:-}" = "--apply" ]; then
    mode=apply
    shift
fi
if [ "$#" -ne 1 ]; then
    echo "Usage: sh desktop/check-live-bubble.sh [--apply] <Hermes source root>" >&2
    exit 2
fi

hermes_src=$(CDPATH= cd -- "$1" && pwd -P)
if [ ! -f "$hermes_src/apps/desktop/package.json" ] ||
   [ "$(git -C "$hermes_src" rev-parse --show-toplevel)" != "$hermes_src" ]; then
    echo "请指定包含 apps/desktop 的 Hermes Git 源码根目录。" >&2
    exit 2
fi
patch_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
patch_file="$patch_dir/live-user-bubble.patch"
test -r "$patch_file"

# Local regression tests may differ even when every production hunk is installed.
if git -C "$hermes_src" apply --reverse --check --exclude='*.test.ts*' "$patch_file" 2>/dev/null; then
    echo "present — 源码已有气泡改动。核对运行中的桌面构建和实际显示顺序。"
elif git -C "$hermes_src" apply --reverse --check --exclude='*.test.ts*' \
        --exclude='*/chat-runtime.ts' --exclude='*/directive-text.tsx' "$patch_file" 2>/dev/null &&
     git -C "$hermes_src" apply --check --include='*/chat-runtime.ts' --include='*/directive-text.tsx' "$patch_file"; then
    if [ "$mode" = apply ]; then
        git -C "$hermes_src" apply --include='*/chat-runtime.ts' --include='*/directive-text.tsx' "$patch_file"
        echo "applied — 实时气泡已有，仅补入附件分行和文件名显示。"
    else
        echo "applicable — 实时气泡已有，可以增量更新附件显示。"
    fi
elif git -C "$hermes_src" apply --check "$patch_file"; then
    if [ "$mode" = apply ]; then
        git -C "$hermes_src" apply "$patch_file"
        echo "applied — 源码和回归用例已更新。运行桌面测试并重建正在使用的客户端。"
    else
        echo "applicable — 补丁可以完整应用。先验收新版自身的显示顺序。"
    fi
else
    echo "diverged — 源码与补丁有差异。检查新版行为，再决定是否移植。" >&2
    exit 1
fi
