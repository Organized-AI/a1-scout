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
- **Messages → Open buying inbox** opens Facebook’s web interface inside Scout, even when search credits are exhausted. Sign in on Facebook there. Use **Browse**, **Listing**, **Inbox** or **All messages** to navigate. While viewing an item, tap **Use current listing for negotiation** to bring the item link into Scout. Confirm the title and price yourself. App links and outside sites are blocked. If Facebook requires an external app or refuses embedded sign-in, that conversation is unavailable here.
- **Review offer on Facebook** keeps your draft beside the web page. Expand **Offer assistant** to edit it, see your private ceiling and any matching refurbished median, or request a suggested response. Edits carry back to the negotiation. Tap **Copy offer**, confirm the seller and listing, paste the offer and tap Facebook’s send button. The local clipboard copy expires after five minutes. **Done** returns to the private negotiation. **Mark sent** records your confirmation. Paste a seller reply to request a new suggestion. Scout does not read or sync your inbox, capture Facebook credentials or send messages automatically.
- Facebook uses a separate, temporary WebKit session by default. To save a sign-in, choose **Messages → Remember Facebook on this device** before signing in. This starts a fresh WebKit profile. The device passcode or biometrics protect access after a lock or restart. Locking Scout or returning after more than five minutes in the background clears temporary access and locks the saved profile. **Forget Facebook on this device** clears that local profile. Facebook controls sign-in expiry.
- **Remind me to follow up** schedules one optional local alert per open negotiation. Rescheduling replaces the previous alert. The text omits listing details, amounts and messages. Cancel in the same panel. Logging a reply on this device or refreshing a closed negotiation clears the alert.

### Physical iPhone checks

1. Open **Messages**, browse a listing, bring it into a negotiation and confirm the item link. Verify sign-in and the Buying inbox on your account. Stop if Facebook requires an external app.
2. Review a draft beside the listing and confirm the copy contains only that draft. Use a consenting test seller to check a send and reply. Confirm returning to the negotiation keeps edits and requires explicit confirmation to mark sent.
3. Try temporary mode, then saved mode. Lock Scout, reopen and cancel device authentication. Check that Facebook stays locked. Unlock and forget the saved session, then verify the next visit starts signed out.
4. Schedule an alert and background the app to check delivery. Repeat with rescheduling, cancellation, a logged reply and denied notification permission.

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
