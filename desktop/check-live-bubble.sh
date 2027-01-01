#!/bin/sh
# Default to a read-only check. Never start a build or a gateway here.
set -eu
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_COMMON_DIR
export GIT_OPTIONAL_LOCKS=0 GIT_NO_LAZY_FETCH=1

mode=check
if [ "${1:-}" = "--apply" ]; then
    mode=apply
    shift
fi
if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo "Usage: sh desktop/check-live-bubble.sh [--apply] <Hermes source root>" >&2
    exit 2
fi
hermes_src=$(CDPATH= cd -- "$1" && pwd -P)
patch_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
patch_file="$patch_dir/live-user-bubble.patch"
test -r "$patch_file"
cd "$hermes_src"
if [ ! -f apps/desktop/package.json ] || [ "$(git rev-parse --show-toplevel)" != "$hermes_src" ]; then
    echo "请指定包含 apps/desktop 的 Hermes Git 源码根目录。" >&2
    exit 2
fi

helper=apps/desktop/src/app/session/hooks/use-message-stream/external-text-prompt.ts
present() {
    # Regression fixtures may differ between a local build and the shared patch.
    git apply --reverse --check --exclude='*.test.ts*' "$patch_file" 2>/dev/null
}
check_clean_targets() {
    # This patch only adds or edits regular files under apps/desktop/src.
    targets=$(git apply --numstat "$@" "$patch_file") || return 1
    [ -n "$targets" ] || return 1
    printf '%s\n' "$targets" | while read -r additions deletions path; do
        case "$path" in
            apps/desktop/src/*.ts|apps/desktop/src/*.tsx) ;;
            *) exit 1 ;;
        esac
        git diff --quiet --no-ext-diff HEAD -- "$path" || exit 1
        git diff --cached --quiet --no-ext-diff HEAD -- "$path" || exit 1
    done
}

if present; then
    echo "present — 源码已有气泡改动。核对运行中的桌面构建和实际显示顺序。"
    exit 0
fi

# Git stash may have parked all tracked files but left the new helper in place.
# Only skip that file when Git verifies the complete added file in reverse.
set --
detail="完整气泡补丁"
if git apply --reverse --check --exclude='*.test.ts*' \
        --exclude='*/chat-runtime.ts' --exclude='*/directive-text.tsx' "$patch_file" 2>/dev/null; then
    set -- '--include=*/chat-runtime.ts' '--include=*/directive-text.tsx'
    detail="仅补入附件分行和文件名显示"
elif [ -f "$helper" ] && [ ! -L "$helper" ] &&
        git apply --reverse --check --include="$helper" "$patch_file" 2>/dev/null; then
    set -- "--exclude=$helper"
    detail="保留内容一致的 external-text-prompt.ts，补入其余文件"
fi

if ! git apply --check "$@" "$patch_file" 2>/dev/null || ! check_clean_targets "$@"; then
    echo "diverged — 目标有本地改动或与补丁不匹配。核对未跟踪文件、暂存区和新版行为，未写入。" >&2
    exit 1
fi
if [ "$mode" = check ]; then
    echo "applicable — ${detail}。先验收新版自身的显示顺序。"
    exit 0
fi
git apply "$@" "$patch_file"
if ! present; then
    echo "写入后运行时代码核对失败，请检查 git diff 和未跟踪文件。" >&2
    exit 1
fi
echo "applied — ${detail}。运行桌面测试并重建正在使用的客户端。"
