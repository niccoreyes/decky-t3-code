# T3 Code for Decky

Check and answer your [T3 Code](https://t3.codes) chats from the Steam Deck's Quick Access Menu (the ••• button), without leaving your game. This is an unofficial plugin.

- Chats that need you come first, then the ones still working.
- Open a chat to see the latest messages and reply.
- **Open T3 Code** shows the full app in Steam's own browser.

## Install

Download the ZIP from [Releases](../../releases), then in Decky: Settings → Developer → Install plugin from ZIP. Current versions are pre-releases.

## Resource use

Nothing runs while the panel is closed: no loop, no timer and no extra program. While it is open, the panel asks the T3 server on your Deck for changes every 5 seconds. The plugin never starts or stops the T3 server.

## Access

- The panel creates a **read-only** pass for the T3 server on the same device. It is listed in T3 as "Decky panel (read only)", renews after 30 days and is removed when you uninstall.
- Replies are sent with the `t3` command.
- Opening the full app for the first time pairs Steam's browser with T3 as "Steam browser". That pairing has normal full access. Remove it in T3's connection settings.

## Requirements

Decky Loader, and T3 Code running on the same Deck. It was made with T3 Code 0.1.18. T3's local interface isn't a published one, so a T3 update can require a plugin update.

## Build

`npm install && ./package.sh`, then in Decky: Settings → Developer → Install plugin from ZIP. Tests: `npm test`.
