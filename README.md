# T3 Code for Decky

Check and answer your [T3 Code](https://t3.codes) chats from the Steam Deck's Quick Access Menu (the ••• button), without leaving your game. This is an unofficial plugin.

- **Needs you** comes first and covers every connected machine.
- Open a chat to see the latest messages, reply, or answer the agent's questions.
- Side chats are listed under the chat they belong to.
- See and answer chats on your other machines, such as a Mac at home.
- **Open T3 Code** shows the full app in Steam's own browser.

## Install

Download the ZIP from [Releases](../../releases), then in Decky: Settings → Developer → Install plugin from ZIP. Current versions are pre-releases.

## Resource use

Nothing runs while the panel is closed. While it is open, the panel holds one connection to the T3 server on your Deck, and T3 reports changes over it as they happen. Nothing is checked on a timer. The plugin never starts or stops the T3 server.

On other machines, the chat you have open and up to eight chats that are working or waiting for you are live. A chat that was newly started there appears when you open the panel or press **Refresh**, because T3 has no live list for linked machines.

## Other machines

The machines must be linked to T3 on your Deck first (`t3 environment list` shows them). Then press **Connect** in the panel and approve "Decky T3 Code panel" on T3's page. The panel never gets more access than you choose there, and replying to a full-access chat needs full access. You can revoke it in T3 under Settings → Sharing & access.

T3 doesn't let outside apps approve permission requests. For those, the panel opens the chat in the full app. Chats on other machines open through app.t3.codes, which has its own sign-in.

## Access

- The panel creates a **read-only** pass for the T3 server on the same device. It is listed in T3 as "Decky panel (read only)", renews after 30 days and is removed when you uninstall.
- Replies to chats on this Deck are sent with the `t3` command.
- Opening the full app for the first time pairs Steam's browser with T3 as "Steam browser". That pairing has normal full access. Remove it in T3's connection settings.

## Requirements

Decky Loader, and T3 Code running on the same Deck. It was made with T3 Code 0.1.18. T3's local interface isn't a published one, so a T3 update can require a plugin update.

## Build

`npm install && ./package.sh`, then in Decky: Settings → Developer → Install plugin from ZIP. Tests: `npm test`.
