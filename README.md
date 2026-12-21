# ChatGPT for Flash

A [Flash](https://github.com/Natuworkguy/Flash) extension that adds
ChatGPT's models as a model provider with two explicitly chosen backends:
the official direct [Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source)
Responses API, or the existing Codex backend. Direct plan usage requires an
eligible ChatGPT Plus/Pro account and the user's consent. Codex also accepts
API-key logins, which use API billing. Once it is installed, they
are picked like any other model:

```text
/model @chatgpt/gpt-5.5
```

They also show in the web UI's model menu, can be a spark's model, and
run sub-agents. Tools, images, thinking effort and streaming in the web
UI all work.

## Direct ChatGPT plan (without Codex)

Install the extension, open **Extensions → chatgpt → Settings** on the
computer running Flash, choose **ChatGPT plan (direct)** under Backend,
choose an Account (or type a new name and save it), and click
**Continue with ChatGPT**. OpenAI opens in that computer's browser to let
you select an account/workspace and explicitly grant ChatGPT plan usage.
If your browser does not open, the login button's output contains a temporary
authorization link. Open it in a browser on the Flash computer within five
minutes. A concurrent login or logout for that account reports that it is
busy rather than waiting for the first attempt.
No API key, Codex install, or separate registration is required.

The signed-in connection is validated and saved separately under
`~/.flash/chatgpt-direct/`; use distinct profile names for different
accounts or workspaces. The saved account menu supports explicitly choosing
one profile at a time. Do not share the directory. Existing Codex profiles
are untouched. To revoke a direct connection, select its account and click
**Sign out**. You can also disconnect Flash from ChatGPT settings.

Direct requests use the selected account's model catalog and only the public
`https://api.openai.com/v1/responses` endpoint, with `store: false` and
streaming. Native Flash tools use client-side function calls; Flash still
enforces all tool permissions. Direct mode has no Codex sandbox or built-in
Codex tools. Other unsupported capabilities are reported, not silently
retried with another backend. Direct mode uses the model's default reasoning.

Eligible direct usage is governed by the selected ChatGPT plan and app
limits, and may consume available credits according to the account's
ChatGPT settings. Before use, click **Manage usage** to review or restrict
app credit spending: https://chatgpt.com/settings/usage. The separate
**Use Codex credits** switch applies only to Codex. Plus plan usage is
shared across apps, not a new per-app allowance. If a request fails or
the limit is reached, Flash never switches accounts, providers, or billing
paths automatically.

This direct integration is for local open-source Flash installations.
OpenAI's [integration overview](https://developers.openai.com/siwc/token-sharing-open-source)
describes separate access for paid/remotely hosted apps. This extension
does not import ChatGPT conversations or API keys.

## Install with Codex (existing backend)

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

1. Select a saved name in **Account**, or type a new short name such as `work` and save it.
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
- The Codex backend uses Python's standard library. Direct sign-in uses
  the `cryptography` library already required by Flash to verify OpenAI's
  signed ID tokens. Both use their own local credential stores.

Flash's tools and keeping Codex's own out rely on parts of Codex's
app-server that it still marks experimental, so a Codex update could
change them. Your conversations go to OpenAI through Codex, so `/stats`
never counts these models as running on your own machine.

## Development

```bash
python -m pytest
```

Tests run against a stand-in for `codex app-server` and local OAuth and
Responses fixtures. They never reach OpenAI. Actual browser consent and
account-specific inference require a real eligible user's sign-in.

MIT licensed. See [LICENSE](LICENSE).
