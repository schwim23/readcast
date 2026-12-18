# Build the iOS app

You need: a Mac with Xcode 16 or later, your paid Apple Developer account signed in to Xcode
(Settings > Accounts), an iPhone on iOS 17 or later, and the Tailscale app on the phone.

This happens on your Mac. The server can live on a different machine (see
[SETUP-SERVER.md](SETUP-SERVER.md)); the Mac only needs to be on Tailscale if you want to test
the API from it.

The Xcode project is generated from `ios/project.yml` with XcodeGen, so the repo has no
hand-edited `.xcodeproj` to conflict.

## 1. Generate the project

```bash
brew install xcodegen
cd readcast/ios
cp Signing.xcconfig.example Signing.xcconfig
```

Edit `Signing.xcconfig`:

- `DEVELOPMENT_TEAM`: your Team ID (developer.apple.com > Account > Membership details).
- `BUNDLE_ID_PREFIX`: a reverse-DNS prefix of yours, e.g. `com.yourname`. The app becomes
  `<prefix>.readcast`, the extension `<prefix>.readcast.share`, and the App Group
  `group.<prefix>.readcast`.

Then:

```bash
xcodegen
open Readcast.xcodeproj
```

Re-run `xcodegen` whenever you add or remove files.

## 2. Signing and the App Group

With automatic signing, Xcode registers both bundle IDs and the App Group for you the first time you
build to a device. Check in each target's **Signing & Capabilities** tab:

- **Readcast** and **ShareExtension** both show your team, and both list the App Group
  `group.<prefix>.readcast` with its box ticked.
- **Readcast** has **Background Modes > Audio** (it comes from `Info.plist`, so Xcode may show it ticked
  under Background Modes or just in the plist; either is fine).

If Xcode says the App Group isn't registered, click the refresh button next to it, or add it at
developer.apple.com > Identifiers > App Groups and tick it on both App IDs.

The token is stored in the Keychain with the App Group as its access group, so both targets can
read it without a separate Keychain Sharing capability.

## 3. Run on your phone

1. Plug in the iPhone (or pair it over Wi-Fi), pick it as the run destination, and press Run.
2. On first launch on a new device, iOS may ask you to trust the developer:
   Settings > General > VPN & Device Management > your Apple ID > Trust.
3. Developer Mode must be on for sideloaded builds: Settings > Privacy & Security > Developer Mode.

## 4. Connect the app

1. Make sure Tailscale is connected on the phone.
2. Open Readcast, enter `https://your-server.<your-tailnet>.ts.net` and the API token, tap
   **Test connection**, then **Save**.

Tip: the token is `READCAST_API_TOKEN` in the server's `.env`. Copy it on your Mac (for example
`ssh your-server 'grep READCAST_API_TOKEN ~/readcast/backend/.env'`) and AirDrop or paste it to the phone.

## 5. Share a link

In Safari (or any app), tap Share and choose **Readcast**. If it isn't in the row, scroll to the end,
tap **More**, and add it to Favorites. The sheet says "Saved" and closes; the article shows up in
the library as Fetching, Summarizing, Recording audio, then Ready.

**Paywalled sites you subscribe to:** share from Safari while signed in. Readcast sends the page as
Safari shows it, so the server gets the full article instead of the teaser. If an article saved
earlier only got the teaser, open it in Safari and share it again; it's replaced. (Other apps'
in-app browsers only share the link.)

**Text:** share text with no link (from Notes, Mail, ...), or tap + in the app and choose **Text** to
paste a newsletter or note.

**Testing without the phone:** in Xcode pick the **ShareExtension** scheme, run it, choose Safari as
the host app in the iOS Simulator, open a page and share it. The Simulator uses your Mac's network,
so the Mac needs to be on Tailscale. To test the offline outbox, turn off Tailscale, share, then
turn it back on and open Readcast.

## 6. Discuss an article

Open an article and tap **Discuss this article**. Type a question, or tap the mic to ask one out
loud. **Talk** starts a hands-free back-and-forth: it listens, answers out loud with the same voice
as the articles, and listens again; tap the mic to interrupt, **End talk** to stop. The first time,
iOS asks for Microphone and Speech Recognition access; recognition runs on the phone when it can.

## 7. Search and ask your library

Pull down on the library to show the search field; results come from everything saved on the
server (not only what's on the phone), with the matching passage under each. The sparkle button
at the top right opens **Ask your library**: the same Discuss sheet, with questions across all
your saves. Saved items an answer drew on are listed under it; tap one to open it. Needs a server
updated to v1.4 or later.

## Keeping Tailscale on

In the Tailscale iOS app, turn on **VPN On Demand** so it reconnects by itself when you leave
home. Without a connection the share sheet still works: links wait on the phone and are sent the
next time the app opens with the server in reach.

## Free vs paid accounts

With your paid developer account, sideloaded builds last a year. For a smoother install, archive and
upload to TestFlight (Product > Archive > Distribute App > TestFlight Internal Only); no App Review
is needed for internal testers.

## Troubleshooting

- **"The server rejected the token"**: the token in the app doesn't match `.env`.
- **Can't connect**: check Tailscale is on, then open `https://your-server.<tailnet>.ts.net/health`
  in Safari on the phone.
- **Readcast missing from the share sheet**: the extension didn't install; check that the
  ShareExtension target signed, then delete and reinstall the app.
- **Audio won't stream but downloads work**: streaming passes the token with an AVFoundation option
  that Apple doesn't document. If a future iOS drops it, download first (swipe right on a row);
  file an issue in the repo and switch streaming to a resource loader.
