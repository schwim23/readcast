# Readcast for Chrome

Save to your Readcast server from a desktop browser: the page you're reading, a link, or
selected text. Built and tested for Chrome; other Chromium browsers (Edge, Brave) load unpacked
extensions the same way but haven't been tried. Nothing to build; Chrome loads this folder as it is.

## Install (unpacked)

1. Get this folder onto the computer you browse on (clone or pull the repo).
2. Open `chrome://extensions` and turn on **Developer mode** (top right).
3. Click **Load unpacked** and choose the `chrome-extension` folder.
4. The options page opens. Enter:
   - **Server address:** the URL you open the Readcast web app at, for example
     `https://your-server.your-tailnet.ts.net`.
   - **API token:** `READCAST_API_TOKEN` from the server's `backend/.env`.
5. Click **Save and test** and choose **Allow** when Chrome asks to let Readcast reach your
   server. It should say *Connected. N items in your library.*
6. Pin the button: puzzle-piece menu in the toolbar, then the pin next to Readcast.

The computer has to be on your tailnet to reach the server, the same as the web app.

To update after pulling new code, click the reload arrow on the Readcast card in
`chrome://extensions`.

## Saving

| How | What's sent |
|---|---|
| Toolbar button, or <kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>S</kbd> (<kbd>Option</kbd>+<kbd>Shift</kbd>+<kbd>S</kbd> on a Mac) | The page as you see it (`{url, title, html}`), then the popup links to it in Readcast |
| Right-click a page > **Save page to Readcast** | Same as the toolbar button |
| Right-click a link > **Save link to Readcast** | Just the link; the server fetches it |
| Right-click selected text > **Save selected text to Readcast** | The selection as a note, with the page's link and title. If that page is already saved, the selection replaces its text |

Sending the page means articles on sites you're signed in to save in full instead of as a
paywall teaser, the same as the iPhone share sheet from Safari. Turn **Send the page as you see
it** off in the options to send only links. Pages Chrome doesn't let extensions read (the
Chrome Web Store, `chrome://` pages, the PDF viewer) fall back to sending the link, or are refused
if they have no web address. Pages over 7.5 million characters also send only the link.

Saves from the right-click menu show a ✓ or ! on the toolbar button; hover over it to see the
message. If the extension isn't set up yet, it opens the options page instead.

The shortcut is only a suggestion: Chrome leaves it unassigned if another extension already uses
it. The options page shows the current shortcut, and you can change it at
`chrome://extensions/shortcuts`.

## Privacy and permissions

- **activeTab, scripting:** read the current page only when you click the button, use the
  shortcut, or pick a Readcast menu item. The extension doesn't run on pages otherwise.
- **Your server's address:** asked for when you click *Save and test*, and only for that host.
- **contextMenus, storage:** the right-click items and your settings.

The server address and token are kept in `chrome.storage.local`, on this computer only; they
aren't synced to your Google account. Nothing goes anywhere but your server.

## Files

| File | What it does |
|---|---|
| `manifest.json` | Manifest V3: permissions, popup, shortcut |
| `background.js` | Service worker: right-click menus, page capture, toolbar badge |
| `lib.js` | Settings, the `POST /api/articles` call, connection test (shared) |
| `popup.html`, `popup.js` | Saves the current tab when opened and shows the result |
| `options.html`, `options.js` | Server address, token, send-page setting |
| `icons/` | Rendered from `assets/logo` by `scripts/render_logo.py` |

The extension uses the server's existing API, so it needs no server changes beyond v1.2 (which
added captured pages and text).
