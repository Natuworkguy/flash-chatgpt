# ChatGPT for Flash

A [Flash](https://github.com/Natuworkguy/Flash) extension that adds
ChatGPT's models as a model provider, **using an account you sign in to with Codex**. ChatGPT logins use included plan usage;
API-key logins use API billing. Once it is installed, they
are picked like any other model:

```text
/model @chatgpt/gpt-5.5
```

They also show in the web UI's model menu, can be a spark's model, and
run sub-agents. Tools, images, thinking effort and streaming in the web
UI all work.

## Install

You need [Codex](https://github.com/openai/codex), signed in with ChatGPT or configured with an API key. This extension
talks to the models through Codex.

```bash
npm install -g @openai/codex     # or: brew install codex
codex login                      # choose Sign in with ChatGPT
```

Then, in Flash:

```text
/extension install github@Natuworkguy/flash-chatgpt
```

Or skip the two commands above: install the extension, then press
**Log in** in its settings (or `/extension press chatgpt login` in the
terminal). It installs Codex with Homebrew or npm if it is not there,
then opens your browser to sign in with ChatGPT. It needs a Flash new
enough to show buttons in an extension's settings.

Or from a folder, to try it out: `/extension install path@/path/to/flash-chatgpt`.

If `codex` is installed somewhere that is not on your PATH, set where it
is in the extension's settings: on Flash's Extensions page, **Settings**
on chatgpt, then **Codex program**. In the terminal:

```text
/extension set chatgpt codex /path/to/codex
```

## Multiple accounts

In Flash, open **Extensions → chatgpt → Settings**.

1. Enter a short name such as `work` in **Account**, then save it.
2. Press **Log in**. In your browser, choose the ChatGPT account you want
   for that name. If the browser signs in with the account it already has
   open, choose the other account on the sign-in page.
3. To switch, save another account name. Use **List accounts** to see
   saved names. Clear **Account** or enter `default` to return to your
   original Codex login; you do not have to sign in again.

From the terminal:

```text
/extension set chatgpt account work
/extension press chatgpt login
/extension press chatgpt accounts
/extension set chatgpt account default
```

Names are case-insensitive and accept letters, digits, hyphens, and
underscores (up to 32 characters, starting with a letter or digit).
Flash takes the selected account for each new request. It never tries
another account if sign-in fails or usage runs out. Switching accounts
does **not** start a new chat: start one yourself if the new account
shouldn't receive the history of the previous conversation.

Codex handles each named profile's sign-in and token refresh in its own
local directory under `~/.flash/chatgpt-accounts/`, using Codex's file
credential storage. An existing Codex login and its config are untouched.
Don't share or copy these directories: they may contain active credentials.

## Authentication and billing

API-key logins are accepted and use API billing. No ChatGPT plan or
included-usage checks apply to API-key requests. Unsigned users are refused.

For ChatGPT logins, every request is checked before anything is sent:
- **A plan with included usage.** Workspaces billed by use are turned
  away.
- **Usage left.** Codex is asked whether your plan's included usage can
  be used right now. Once it is used up, the request is refused with the
  time it comes back, so credits you have bought for Codex are never
  spent here. Pick another model with `/model` meanwhile.

If the limit runs out in the middle of an answer, Flash says so and
stops there.

**Use credits.** To go on with Codex credits you have bought once the
included usage is used up, turn on **Use credits** in the extension's
settings (or `/extension set chatgpt credits on`). With it on, workspaces
billed by use are let in too. If there are no credits left, the request
is refused and says so. It is off by default.

## Models

`/model` lists what your plan offers, as Codex lists them (the ones it
hides from its own picker are left out). The list is kept for ten
minutes. Every name is the model's id: `@chatgpt/<id>`.

## Settings

| Setting | Meaning |
| --- | --- |
| Account | The named account to use. Blank or `default` uses your original Codex login. |
| Log in | Installs Codex if needed, then signs in to the selected account. |
| Saved accounts | Lists local account names and marks the selected one. |
| Effort | How hard the model thinks: `model default`, `low`, `medium`, `high` or `xhigh`. While a `@chatgpt` model is in use it is a slider in Flash's message box, beside the model, with Default as a chip above it. A reply Flash asks to think harder (Think harder, or Flash deciding a message needs it) goes as hard as the model does. |
| Codex program | Where `codex` is, if it is not on your PATH. |

## How it works

- **Flash's tools are the only tools.** This extension starts Codex with
  its apps and plugins disabled, overrides every configured MCP server to
  disabled for the thread, then checks that no Codex-side tools remain
  before the model gets the request. If isolation cannot be verified, it
  stops instead of sending the turn. Everything the model does goes through
  Flash's tools, and Flash asks before running anything as it always does.
- **Each request is a fresh thread that is not kept.** The conversation
  so far goes into it as it was (messages, tool calls and their results,
  pictures), and one turn runs. When the model calls tools, they go back
  to Flash, which runs them and asks again with the results.
- **Thinking** is not shown. The model thinks as hard as asked, but its
  written summary is left out, so Flash's loader stays as it is while
  it works.
- Only Python's standard library is used, so nothing is installed into
  Flash.

Flash's tools and keeping Codex's own out rely on parts of Codex's
app-server that it still marks experimental, so a Codex update could
change them. Your conversations go to OpenAI through Codex, so `/stats`
never counts these models as running on your own machine.

## Development

```bash
python -m pytest
```

The tests run against a stand-in for `codex app-server` and never reach
OpenAI.

MIT licensed. See [LICENSE](LICENSE).
