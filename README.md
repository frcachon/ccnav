# ccnav

Browse, pin and resume your [Claude Code](https://claude.com/claude-code) sessions from the terminal.

Run `ccnav` in any directory. It shows the sessions of that directory first, then the ones of every other directory, most recent first.

![ccnav showing pinned sessions, the current directory and a preview](https://raw.githubusercontent.com/frcachon/ccnav/main/docs/screenshot.png)

## Install

You need Python 3.10 or later, macOS or Linux, and Claude Code.

```sh
uv tool install ccnav
```

`pipx install ccnav` works too. To update it, run `uv tool upgrade ccnav`.

## Keys

| Key | Action |
|---|---|
| `↑` `↓` | Move |
| `Enter`, `o` | Open the session in its directory, or go to it if it is already open |
| `O` | The same, in a new tab. Only inside tmux and cmux |
| `p` | Pin or unpin in its directory `◆` |
| `g` | Pin or unpin globally `★` |
| `r` | Rename, like `/rename` inside Claude Code |
| `d` | Move to the trash |
| `n` | New session in the selected directory |
| `c` | Copy the command that resumes the session |
| `Space` | Collapse or expand the directory |
| `z` | Collapse or expand all directories |
| `←` `→` | Collapse, expand |
| `/` | Search by title, first prompt or directory. `Esc` clears it |
| `a` | Show or hide empty sessions and the ones made by scripts |
| `t` | Trash: restore sessions or delete them forever |
| `?` | Help |
| `q` | Quit |

When you leave Claude Code you are back in the directory where you ran `ccnav`.

## Open sessions

The list updates itself every two seconds, so you can leave ccnav open in a panel and see what each session is doing:

| Mark | Meaning |
|---|---|
| `◐` | Claude is working |
| `▲` | Claude is waiting for you, for example to accept a permission |
| `●` | Open and quiet |

Press `Enter` on one of them to go to its terminal. This works when ccnav runs inside [tmux](https://github.com/tmux/tmux) or [cmux](https://cmux.com). In other terminals, ccnav asks whether to open the session a second time.

Close a session before renaming or deleting it.

## Pinned sessions are protected

Claude Code deletes sessions after 30 days by default. ccnav keeps a copy of the ones you pin, so you can still open them. The copy is a hard link when the disk allows it, which takes no extra space.

## Options

If you always start Claude Code with the same options, save them:

```sh
ccnav --set-command "claude --permission-mode auto"
```

Aliases do not work here: write what the alias stands for.

ccnav uses Claude Code's folder, `~/.claude`, or `CLAUDE_CONFIG_DIR` if you set it. To change the colors, set `TEXTUAL_THEME`, for example to `textual-light`.

## Your data

- ccnav does not use the network.
- The only thing it writes inside a session is its name. Deleting moves the files to ccnav's trash, which never empties itself.
- Pins, protected copies and the trash are in `~/.local/share/ccnav`, or under `XDG_DATA_HOME` if you set it.
- The format of Claude Code's session files is internal and can change in any release. ccnav skips what it does not understand. If something stops working after an update, please [open an issue](https://github.com/frcachon/ccnav/issues).

## Development

```sh
uv sync
uv run ccnav
uv run pytest
```

The tests use made-up sessions and never touch your real ones.

## License

[MIT](https://github.com/frcachon/ccnav/blob/main/LICENSE). This is an unofficial project, not affiliated with Anthropic.
