# Claude Usage Ring

Your Claude and Codex plan limits as small rings on the Windows taskbar.

![The widget on the taskbar, transparent and black](docs/preview.png)

## Why

Claude and Codex plans have a 5-hour limit and a weekly limit. To see how much is left you normally stop and open `/usage`. This widget keeps those numbers in view, so you can pace a long session instead of being cut off in the middle of it.

## What you get

- **5h** and **Week** for Claude, and the same two for Codex: percent used, and when each limit resets.
- Show Claude, Codex or both, each as used or left, with the limits you want. A ring group you turn off, or Codex when it is not installed, is hidden.
- Ring colour: green, yellow from 60%, red from 85%. Grey means the numbers are old or could not be updated; hover to see why.
- Transparent or black background.
- Docked on the taskbar, or dragged anywhere on any screen.
- Tells you when your Claude login is about to end (yellow dot) or has ended, and signs you in again with one click.
- Hides while you use a fullscreen app.

## Install

You need Windows 11 (Windows 10 is not tested), [Python](https://www.python.org/downloads/) 3.10 or newer, and [Claude Code](https://code.claude.com/docs/en/setup) signed in with a Claude plan (not an API key). For Codex rings, use Codex signed in with ChatGPT.

In PowerShell:

```powershell
py -m pip install https://github.com/longvo92/claude-usage-ring/archive/refs/heads/main.zip
Start-Process pyw "-m claude_usage_ring"
```

The widget appears at the left end of the bottom taskbar. If that spot is already used, for example by the Widgets button or left-aligned icons, [drag it](#options) to a free one. It runs in the background with no console window, so you can close PowerShell.

## Run at startup

Right-click the widget and tick **Start with Windows**. It then starts in the background each time you sign in. Untick it to stop that.

## Options

Right-click the widget:

| Menu | What it does |
|---|---|
| Sign in to Claude… | Opens a small window that runs `claude auth login`; finish in your browser. The widget updates by itself afterwards |
| Refresh now | Updates the numbers now instead of waiting (every 5 minutes) |
| Claude / Codex | One submenu each. **Show** hides or shows that ring group (at least one stays on; Codex is greyed out when it is not installed). **Used** or **Left** picks whether its rings show how much you have used or how much is left; the colour always follows what is used. Tick or untick **5h** and **Week** to choose its limits |
| Background | **Transparent** or **Black**. Black is easier to read over a light window |
| Allow dragging | Tick it, then drag the widget anywhere. Untick it to lock the position |
| Back to taskbar | Returns the widget to its place on the taskbar |
| Start with Windows | Runs it in the background at sign-in |
| Exit | Closes the widget |

## When your login ends

A Claude Code login lasts a limited time, and using it does not extend it. From 7 days before the end, a yellow dot appears on the widget. Once the login has ended, the widget shows **Sign in to Claude**: click it, then finish in your browser.

## Update

Choose **Exit** in the widget's menu, then repeat the two commands under [Install](#install).

## Privacy and limits

- Codex numbers come from the session logs Codex writes in `~/.codex` (or `CODEX_HOME`). The widget only reads those files: no token, no network. They are as fresh as your last Codex turn, and a limit whose reset time has passed shows 0% until you use Codex again.
- Each time it gets your Claude numbers, it saves them to `%LOCALAPPDATA%\claude-usage-ring\history.jsonl`, so other tools on your computer can show usage over time. The file holds only times, percentages and reset times. It is kept under about 10 MB, and deleting it is safe.
- The widget reads the sign-in token Claude Code keeps on your computer and sends it only to `api.anthropic.com`. It does not store, log or share it.
- When that token has expired, it runs one very short `claude -p` request so Claude Code renews it. That request counts against your plan and may start a new 5-hour window. It only runs while you are using the computer, or when you choose **Refresh now**.
- For Claude, the usage address it calls is not publicly documented, so it may stop working at any time. Anthropic's [terms on credential use](https://code.claude.com/docs/en/legal-and-compliance) do not say whether a tool like this is allowed. Decide for yourself whether to use it.

This is an unofficial project, not made or endorsed by Anthropic.

## Uninstall

Untick **Start with Windows**, choose **Exit**, then:

```powershell
py -m pip uninstall claude-usage-ring
```

## License

[MIT](LICENSE)
