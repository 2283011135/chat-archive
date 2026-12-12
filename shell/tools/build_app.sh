#!/usr/bin/env bash
# 把 Electron 壳打包成 ChatArchive.app：双击启动、可加入 macOS 登录项。
# 仅替换 Resources/app 与 Info.plist/图标，不改 Electron 运行时本身。
# 用法：tools/build_app.sh（在 shell/ 目录下执行或从任意目录调用均可）
set -euo pipefail
cd "$(dirname "$0")/.."                     # shell/

APP="build/ChatArchive.app"
SRC_ROOT="$(cd .. && pwd)"                  # chat-archive 仓库绝对根
ELECTRON_APP="node_modules/electron/dist/Electron.app"

[ -d "$ELECTRON_APP" ] || {
  echo "找不到 Electron 运行时：$ELECTRON_APP（先 npm install）" >&2; exit 1; }

echo "==> 清理并复制 Electron 运行时"
rm -rf "$APP"
mkdir -p build
# ditto 而非 cp -R：cp 在带 com.apple.provenance 的文件上会被沙箱代理拦备份
ditto "$ELECTRON_APP" "$APP"

echo "==> 注入应用源码（main/preload/sidecar/overlay/assets）"
APP_RES="$APP/Contents/Resources/app"
rm -rf "$APP_RES" "$APP/Contents/Resources/chat_archive" "$APP/Contents/Resources/web"
mkdir -p "$APP_RES"
cp main.js preload.js state.js sidecar.js package.json "$APP_RES/"
cp -R overlay assets "$APP_RES/"
# 后端与网页随包分发：sidecar 以 __dirname/.. 即 Resources 为根，包内自带
# chat_archive 与 web，Release 产物因此不依赖本机仓库路径、无需再写死绝对路径
cp -R "$SRC_ROOT/chat_archive" "$APP/Contents/Resources/chat_archive"
cp -R "$SRC_ROOT/web" "$APP/Contents/Resources/web"
rm -rf "$APP/Contents/Resources/chat_archive/__pycache__"
# node_modules 不需要：运行时零依赖（electron 即运行时本身）

echo "==> 生成 icon.icns（512/1024 源，iconutil 组装）"
ICONSET="build/icon.iconset"
rm -rf "$ICONSET"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
done
sips -z 32 32  assets/icon@2x.png --out "$ICONSET/icon_16x16@2x.png"  >/dev/null
sips -z 64 64  assets/icon@2x.png --out "$ICONSET/icon_32x32@2x.png"  >/dev/null
sips -z 256 256 assets/icon@2x.png --out "$ICONSET/icon_128x128@2x.png" >/dev/null
sips -z 512 512 assets/icon@2x.png --out "$ICONSET/icon_256x256@2x.png" >/dev/null
cp assets/icon@2x.png "$ICONSET/icon_512x512@2x.png"
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/icon.icns"
rm -rf "$ICONSET"

echo "==> 主可执行改名 + Info.plist 补丁"
mv "$APP/Contents/MacOS/Electron" "$APP/Contents/MacOS/ChatArchive"
PLIST="$APP/Contents/Info.plist"
set_or_add() {
  /usr/libexec/PlistBuddy -c "Set :$1 $2" "$PLIST" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Add :$1 string $2" "$PLIST"
}
set_or_add CFBundleName "chat-archive"
set_or_add CFBundleDisplayName "chat-archive 对话归档"
set_or_add CFBundleExecutable "ChatArchive"
set_or_add CFBundleIconFile "icon.icns"
set_or_add CFBundleIdentifier "io.github.chatarchive"

echo
echo "完成：$PWD/$APP"
du -sh "$APP" | awk '{print "  大小 "$1}'
echo "启动：open $APP"
