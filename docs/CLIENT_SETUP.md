# Connect an AI app to Life Coach

Life Coach speaks MCP, so any MCP-capable AI app can use it. There are two servers. You can use
either one or both. See [ADR-0001](adr/0001-two-mcp-servers.md) for why.

| | Local server | Remote server |
| --- | --- | --- |
| Where your goals live | Files on your own computer | A Postgres database run by whoever hosts it |
| Login | None. You are the only user | Yes, through your identity provider (OAuth) |
| Set up by | You, in about five minutes | The person who deploys it, see [DEPLOYMENT.md](DEPLOYMENT.md) |

**A note on privacy.** "Local" means we do not store your goals on a server. The AI app you connect
still sees what the tools return, and its model provider sees what you share in the chat. Check
that app's privacy settings. Life Coach is a coaching aid, not a licensed financial, medical or
legal advisor.

## Local server

### 1. Install

You need Python 3.10 or newer.

```bash
git clone https://github.com/subin1011/life-coach.git
cd life-coach
make setup
```

This creates `.venv/` and installs the `lifecoach-mcp-local` command at
`.venv/bin/lifecoach-mcp-local`. Note the full path, because most apps start the command from a
different folder.

### 2. Pick a data folder

Choose a folder outside the git repository, for example `/home/you/lifecoach-data`. Use an
absolute path. It is created for you, readable only by you. Back it up like any other personal
folder. Your custom domains and skill packs live inside it too.

### 3. Add it to your AI app

Most apps take a JSON block like this (the file name and menu differ per app, so look for "MCP
servers" in its settings or docs):

```json
{
  "mcpServers": {
    "lifecoach": {
      "command": "/home/you/life-coach/.venv/bin/lifecoach-mcp-local",
      "env": { "LIFECOACH_DATA_DIR": "/home/you/lifecoach-data" }
    }
  }
}
```

Claude Code can add the same thing from a terminal:

```bash
claude mcp add lifecoach --env LIFECOACH_DATA_DIR=/home/you/lifecoach-data \
  -- /home/you/life-coach/.venv/bin/lifecoach-mcp-local
```

Restart the app. The server talks over standard input and output, so it never opens a network port.

### 4. Try it

Ask the assistant: "Use Life Coach to call ping." You should get a short reply. Then try the
"set goal" prompt, or say "Help me turn this into a SMART goal: ..." and follow the questions.

### If it does not start

- The server exits with code 2 and one line on stderr when the data folder cannot be created or
  written. Fix the path or its permissions.
- If your app shows "command not found", use the full path to `lifecoach-mcp-local`.
- Setting `LIFECOACH_ENV` to anything but `local` stops the server with an error message (and a
  longer error trace). Leave it unset.
- Your app's MCP log shows the server's messages. They are JSON lines with passwords, tokens and
  e-mail addresses removed.

## Remote server

Ask the person who runs it for the **MCP URL**, for example `https://coach.example.com/mcp`.

1. In your AI app, add a custom connector or remote MCP server and paste that URL. The app must
   support streamable HTTP and OAuth, and the URL must be `https`.
2. The app opens your identity provider's login page. Sign in and approve.
3. Choose the access you are happy with. Each permission (scope) allows one kind of action:

| Scope | Allows |
| --- | --- |
| `goals:read` | View goals, milestones and domains |
| `goals:write` | Create, change and archive goals |
| `progress:read` | View progress and weekly reviews (this also shows goal titles) |
| `progress:write` | Record check-ins |
| `reminders:manage` | View and change reminders |

For a read-only assistant grant the two read scopes only. Your data is always tied to your own
login, so nobody else can see it.

### Remote problems

| You see | Likely cause and fix |
| --- | --- |
| `401` or a login loop | The sign-in expired or the token is for another service. Sign in again. The host should check the issuer and audience settings in [IDP_SETUP.md](IDP_SETUP.md). |
| "Missing required scope: goals:read." | You did not grant that permission. Reconnect and grant it. |
| `421 Invalid Host header` | The host has not added its public name to `LIFECOACH_MCP_ALLOWED_HOSTS`, or its proxy changes the Host header. |
| `403` on a browser app | The app's address is not in `LIFECOACH_MCP_ALLOWED_ORIGINS`. |
| "RATE_LIMITED" | Too many calls in the host's rate-limit window (60 seconds unless changed). Wait and try again. |
| "GOAL_NOT_FORMATTED" | The goal is still a draft. Finish formatting it, then coach it. |

Each error is explained in [ERRORS.md](ERRORS.md).
