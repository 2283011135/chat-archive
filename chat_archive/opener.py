"""跳回原对话：WorkBuddy 深链 / codex·claude 终端恢复。

WorkBuddy 是 Electron 应用，注册了 workbuddy:// scheme，可直接深链打开会话。
codex 与 claude 是终端 CLI，不注册任何 URL scheme（所以没有深链），
但两者都支持按会话 ID 恢复：
  codex resume <session_id>    接受 UUID 或会话名
  claude --resume <session_id> 接受 UUID 或会话标题
索引库里两个来源都存了 session_id（UUID）与 cwd，可拼出完整命令，
经 AppleScript 唤起 Terminal 执行，等效实现「跳回原对话」。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

# 终端 CLI 的会话恢复命令模板（两处 session_id 均为 UUID）
RESUME_CMD = {
    'codex': 'codex resume {sid}',
    'claude': 'claude --resume {sid}',
}


def _sh_quote(s) -> str:
    # shell 单引号包裹，内部单引号转义（路径含空格/引号都能安全传递）
    return "'" + str(s).replace("'", "'\\''") + "'"


def resume_command(source: str, cwd, session_id: str) -> str:
    """拼出终端恢复命令：cd <cwd> && <cli> resume <session_id>"""
    cmd = RESUME_CMD[source].format(sid=_sh_quote(session_id))
    if cwd:
        cmd = 'cd ' + _sh_quote(cwd) + ' && ' + cmd
    return cmd


def open_in_terminal(command: str):
    """唤起 Terminal 执行命令（新窗口）。返回 (是否成功, 说明)。

    实现走 LaunchServices：写 .command 临时脚本 + open -a Terminal。
    不用 osascript 控制 Terminal——那需要「自动化」TCC 授权，
    沙箱/无人值守环境里拿不到授权会直接挂住。
    脚本末尾 exec $SHELL：命令退出后窗口里留下交互 shell，不闪退。
    """
    script_path = Path(tempfile.gettempdir()) / 'chat-archive-resume.command'
    try:
        script_path.write_text(
            '#!/bin/bash\n' + command + '\nexec "$SHELL"\n',
            encoding='utf-8')
        os.chmod(script_path, 0o755)
        r = subprocess.run(['open', '-a', 'Terminal', str(script_path)],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f'唤起 Terminal 失败：{e}'
    if r.returncode != 0:
        return False, (r.stderr or 'open 返回非零').strip()
    return True, '已在 Terminal 打开新窗口并执行'
