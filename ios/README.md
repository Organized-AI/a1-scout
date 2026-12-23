# A1 Scout for iPhone and iPad

Open **A1Scout.xcodeproj** in Xcode 26 or newer. The app targets iOS 17 and later and has no third-party packages. Install iOS platform support and a simulator runtime in Xcode Settings → Components. Select the A1Scout scheme and an iPhone simulator, then choose Run. To install on your own iPhone, choose your team in Signing & Capabilities and select the connected phone. Change the bundle ID if your team needs a unique identifier.

## Try it without an account

Choose **Explore with sample data**. Open Settings to switch between a running download, a mounted idle drive, an ejected drive, a disconnected drive and an offline Mac. In this mode, run, eject and mount change only the sample state. Leave demo from Settings.

## Connect your Mac

Use the Scout token from your Mac’s `~/.nvme-stash/scout.env` in the secure sign-in field. The app authenticates against the A1 Scout Worker at `a1-scout.jordan-691.workers.dev` and saves the token in this device’s Keychain after a successful activity read. Sign out in Settings to remove it. The app uses an ephemeral session with redirects disabled.

- **Drive** shows the Mac heartbeat, mounted state, free space, progress, current item, queue and license blockers. Confirming Run now, Eject A1 or Mount A1 in live mode sends a real request to the Mac agent. Wait for the drive to report Ejected before unplugging it.
- **Picks** searches the highest-ranked new picks returned by the API (up to 300) and opens their GitHub or Hugging Face pages. The app does not approve downloads.
- **Bench** shows the best successful result in each suite. Expand a suite to compare the other results. Ties favor higher token throughput.

The app refreshes activity while active every 8 seconds during a run or pending command and every 30 seconds when idle. Pull down for a full refresh. Other lists refresh approximately every two minutes. The Mac agent must be running for live drive control.

## RAM Scout

Use **Browse RAM Scout** on the sign-in screen or the **RAM Scout** tab when connected. The offline A1 demo keeps live services hidden.

- **Market** reads the public rankings from RAM Scout. Search by Mac or chip, filter by Marketplace, and open a deal for its listing and 30-day comparison. **Check a Mac price** compares a seller quote to refurbished asking prices by chip, family and memory. Each configuration uses its own latest observed date and price series. A cached listing or an old observation may no longer be available.
- **Negotiations** accepts the RAM Scout owner key or sync passphrase. It stays in memory for this session. Lock manually or return after more than five minutes in the background to require another unlock. Saved negotiations and recorded messages remain in the private RAM Scout workspace.
- Choose **Negotiate** on an eligible Facebook item, or paste a canonical Facebook Marketplace item link to start even when searches are over budget. Enter the asking price and your private opening, counter, final and walk-away amounts. Reopening an active item keeps its existing limits.
- Review suggested drafts and device checks. Edit your text and copy it to the local clipboard for up to five minutes. The app opens the listing unless you supply a numeric Messenger conversation URL. Confirm the seller and send manually in Messenger. **Mark sent** only records what you sent. Paste the reply and optionally specify the counter to request the next suggestion. No Facebook credentials, inbox access or automatic sending are involved.

## Checks

From the repository root, run `ios/test.sh` for offline Swift checks. The tests need the macOS Swift toolchain and never call the Worker. For an unsigned device build with the app icon and iOS runtime installed, run

```sh
xcodebuild -project ios/A1Scout.xcodeproj -scheme A1Scout \
  -destination 'generic/platform=iOS' -configuration Release CODE_SIGNING_ALLOWED=NO build
```

On a machine with only the SDK, this compile check skips the icon compiler and signing. It does not produce an installable build.

```sh
xcodebuild -project ios/A1Scout.xcodeproj -target A1Scout -sdk iphoneos \
  -configuration Release CODE_SIGNING_ALLOWED=NO EXCLUDED_SOURCE_FILE_NAMES=AppIcon.icon build
```
