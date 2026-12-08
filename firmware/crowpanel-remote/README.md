# crowpanel-remote — BM83 wireless remote

The solar-monitor wall HMI (Elecrow CrowPanel 7.0", ESP32-S3-WROOM-1-N4R8,
800x480 RGB, GT911 touch) repurposed as a wireless remote for the BM83 audio
unit. Display/touch/power bring-up is copied verbatim from
`solar-monitor/firmware/crowpanel-hmi` — same physical panel; the previous
solar firmware stays recoverable from that repo at any time.

## Now Playing and Settings

The controller recovers separate artist and album fields from the captured
Windows web-player form `Plini — Sunhead - EP`. Recovery requires a missing
album, only AVRCP attributes 1/2/4 (optionally a blank 3), track number `0`,
and exactly one spaced em dash in the artist field. Existing album fields and
other reply profiles remain unchanged. Album suffixes such as ` - EP` stay
intact, so artwork lookup receives the complete album name. The Nextion uses
an ASCII dash for unavailable text rather than sending its internal Unicode
placeholder to the display.

CrowPanel metadata labels include matching Montserrat glyphs for accented
European Latin letters such as `é` and `â`, plus European punctuation. Original
UTF-8 text is preserved for artwork searches. See [font coverage and source
provenance](fonts/README.md) for the supported ranges and reproducible assets.

The main 800×480 page shows title, artist, album, playback state, elapsed
time, total time and a display-only progress bar. The 200×200 artwork area
automatically shows a matching cached or downloaded cover when available,
and a status placeholder otherwise. The **Settings** button opens a
second page containing Power, Pair, EQ, **Wi-Fi / Artwork** and **Volume hosts**.
The Pair button controls BM83 audio pairing; **Pair new host** inside Volume hosts
opens the controller's BLE volume-host pairing window. To remove one saved volume
host, use **Disconnect**, select that host, then **Forget** and confirm its name
and identifier. The native controller disables the legacy global bond-erase
command, so Settings does not expose an Erase BLE bonds button. See the
[handoff guide](../../docs/guides/ble-volume-handoff.md) for switching hosts and
interpreting confirmed status. Compact Previous,
Play/Pause, Next and Volume −/+ controls remain available on both pages.
Battery/supply indication and screen-wake gesture suppression are preserved.
The current EQ mode is displayed beneath the battery, using the audio unit's
latest state rather than counting remote button presses.

Windows PC and iPhone playback are the intended verification targets. The
source must provide AVRCP metadata and timing to BM83: forwarding cannot
recover data withheld by the source. Missing values show unavailable text or
`--:--`; they never start a clock from the connection time. Mac support is
optional and its previously observed missing metadata is not repaired here.

The progress bar replaces the relative volume slider. It does **not** accept
drag-to-seek input: there is no arbitrary-position seek command in this build.
The documented BM83 UART path does not support cover-art retrieval. Optional
artwork instead comes from an online catalog lookup on the CrowPanel, using
the forwarded track text; see [Automatic artwork](#automatic-artwork). No
computer or helper application is needed during playback.

The shared controls emit the **same token vocabulary the Nextion sends over
UART** (`BT_VOLUP_P` / `BT_VOLUP_R` press-release pairs for the volume
buttons' hold-and-repeat, single tokens otherwise — see
`../../docs/guides/nextion-setup.md`). Volume buttons release on both finger lift and
press loss. The existing screen-wake gesture suppression remains in place.
BLE Pause/Enable and network retry are remote-only controls. BLE status uses a
separate `BLS2` frame; legacy `BMS2` Now Playing frames keep their existing format.

BLE status is exactly 21 bytes, with all multi-byte fields big-endian:
`BLS2` (4), boot session u32 (4), status sequence u32 (4), mode u8 (1),
flags u8 (1), last validated BLE request sequence u32 (4), error u8 (1),
then CRC16-CCITT-FALSE over the first 19 bytes (2). Status is sent at most
once per second through the same completion/backoff guard as BMS2, after
an in-flight BMS2 snapshot finishes. The 32-bit ordering window permits
recovery after long reception gaps without resetting replay protection;
its half-window is about 68 years at one report per second. Duplicate,
older and retired-session reports never renew freshness. Status expires
after three seconds, independently of the audio metadata channel.

Pause/Enable completion requires a newer report from the same boot that
echoes the exact request and confirms the resulting radio state. Intent or
a radio ACK alone cannot confirm completion. Paused requires a ready
adapter, no connected central and no advertising. Both ends must support
BLS2; the development-only 19-byte BLS1 format is rejected rather than
interpreted as current status. Update the controller libraries and CrowPanel
firmware together; mixed versions leave this control unavailable.

The volume buttons keep their existing press/release hold-and-repeat
behavior. The source may still ignore a delivered BLE HID key; counting
requests cannot establish its actual volume.

Every token is logged to serial AND transmitted over ESP-NOW, unicast to
the audio unit, with modem power-save off on the remote. Without artwork
Wi-Fi configured, both boards use unassociated STA mode. The unit's WiFi
channel isn't fixed, so the remote finds it at boot by probing every
channel 1–13 three times for a hardware ACK and taking the centre of the
best-scoring run (neighbouring channels sometimes ACK at bench range):
`[espnow] audio unit found on chN (acks per ch1-13: ...)`. Each token is
retried up to 4× until ACKed (same `<seq>`, so the receiver drops repeats);
two undelivered tokens in a row trigger a rescan (at most every 10 s). The
heartbeat shows `espnow=<delivered>/<sent> rt=<retries> ch=<channel>`
(`ch=0` = not found).

With artwork Wi-Fi enabled, both boards join the same 2.4 GHz access-point
BSSID and ESP-NOW follows that AP's channel. The remote does not hop channels
while associated, scanning or joining. A lost audio-unit link causes Wi-Fi to
pause so local ESP-NOW discovery can recover controls. Transport health comes
from fresh, validated BMS2 playback or BLS2 BLE-status messages; radio ACKs
alone are insufficient. Playback text and time still expire independently
when BMS2 is stale.

After an automatic pause, three seconds of continuously fresh transport allow
this panel to rejoin its existing committed AP profile. The local attempts
have a five-second initial cooldown, then 30/60-second backoff, and stop after
three unsuccessful or unstable joins. Thirty seconds of connected Wi-Fi and
fresh transport rearm that budget. Recovery never sends `NET_RETRY` or resets
the controller. Pending USB enrollment and explicit disabled states do not
gain automatic permission; sleep preserves the reason and attempt budget.
Use **Retry both** to start another episode after the budget is exhausted.
That explicit action requests controller retry, which the controller refuses
while USB is connected; the panel still retries its own association.

- token frame, remote → unit: `BMR1:<seq>:<token>`
- state frame, unit → remote: binary `BMS2` snapshot fragments (see below)

`<seq>` lets the receiver drop duplicates. The footer shows the last
action and whether it was sent or got no response. Serial logs retain
the exact token and `ok` / `no-ack` / `off` delivery status. A radio ACK
only confirms delivery to the peer radio; it does not prove playback,
audio-unit power state, or a resulting source-volume change. The peer MAC in
`espnow_link.cpp` is the audio unit's WiFi STA MAC (`DC:B4:D9:0C:6E:8C`,
printed by the unit's `[REMOTE] ESP-NOW receiver up: own-sta=...` boot
line) — not the `MAC:` value in its `boot_out.txt`, which differs.

The CircuitPython receiver (`firmware/circuitpython/lib/remote`) merges control
tokens into the existing Nextion dispatch. Its state publisher separately
forwards cached BM83 observations, without adding AVRCP requests or changing
the audio, AUX, power or volume backend.

### State return channel

`remote/now_playing.py` and `include/now_playing.h` define BMS2. Each binary
frame is at most 64 bytes: magic `BMS2`, boot-session u32, snapshot-sequence
u16, fragment index/count u8, total payload length u16, CRC16-CCITT-FALSE u16,
then up to 48 payload bytes. Multi-byte integers are big-endian. The payload
contains source flags, playback status, EQ mode, duration/position/sample-age
in milliseconds and three UTF-8 strings bounded to 96 bytes each.

Only a complete validated snapshot changes the display. The paired-unit MAC
is checked before frames enter a bounded 16-frame queue; WiFi callbacks never
call LVGL. Sequences and boot sessions reject duplicates and old snapshots.
Periodic full snapshots heal loss and refresh a waking panel. Rescanning after
wake discards buffered frames and the display awaits fresh source state.
After expiry, a new fragment-zero-led, validated snapshot can resynchronize
the sequence even after a long outage; partial frames cannot revive old state.

The controller permits one outstanding state send and spaces frames by at
least 40 ms. Ordinary timing updates do not abort a snapshot in flight;
track, playback-state and transport boundaries do. A snapshot has a bounded
two-second send window. CircuitPython's native send API can itself retry for
up to two seconds on driver memory exhaustion, despite the completion guard.
Actual Windows web-player playback kept the BM83 UART healthy and snapshots
fresh during associated-Wi-Fi artwork fetching; that check does not force the
driver's memory-exhaustion path.

Snapshots expire after six seconds without a new complete update. Playing
time advances only from a genuine source position, for at most five seconds
without another source sample; radio refreshes do not make old timing fresh.
This source-age limit also applies to paused or stalled displayed positions.
Genuine nonzero source positions remain usable when the total duration is
unknown; a zero position with unknown duration remains unavailable.
An explicit clock-motion flag permits interpolation only after actual source
positions advance. Equal positions persisting at least 500 ms hold the clock,
even if a source still reports Playing. Closely spaced duplicate observations
do not freeze a coarse source clock. Unicode spacing is normalized to ordinary
spaces; meaningful UTF-8 names are retained, with missing glyphs diagnosed on
serial when text changes.
Pause, seek and track changes use subsequent source observations. Off, AUX,
disconnect and suspended AVRCP sessions clear the old remote track cache.

## Automatic artwork

The CrowPanel looks up a cover for the playing album in public music
catalogs, using the forwarded artist, album and title text. Which catalogs it
asks, and in what order, is fixed when the firmware is built, by
`ARTWORK_APPLE_CATALOG`:

| Setting | Catalogs asked, in order |
|---|---|
| `2`, set by this directory's `platformio.ini` | Apple's catalog search, then MusicBrainz and the Cover Art Archive (Deezer after an archive 404) |
| `1` | MusicBrainz and the Cover Art Archive (Deezer after an archive 404), then Apple's catalog search |
| `0`, the default of a build that sets nothing | MusicBrainz and the Cover Art Archive (Deezer after an archive 404) only; Apple is never contacted |

A later catalog is asked when the earlier ones have no cover or cannot
answer. A miss is recorded only when every catalog asked gave a definite
answer; after a network or TLS failure the lookup is repeated instead. Each
start logs the build's order, for example
`[artwork] catalogs=am cache=BMART008`: `a` is Apple's catalog and `m`
MusicBrainz with the Cover Art Archive and its Deezer fallback, and the last
field names the SD cache format. In either catalog a search only supplies
candidates; its ranking or score is never accepted on its own. This is a
catalog match, so a cover is not guaranteed for every track or edition. An
ambiguous result, a generic artist name such as `Various Artists`, or an
incomplete or oversized reply supplies no cover: a wrong cover is worse than
none. MusicBrainz also passes over any release group it lists as a
compilation. Apple's catalog does not: with setting `1` or `2`, a track from a
compilation, soundtrack or best-of can get that album's cover from Apple when
the album's name and the track's or album's artist equal the source's, as
described below. Online searches send the relevant track text to Apple's
catalog search (settings `1` and `2`), MusicBrainz and, after an archive 404,
Deezer. Each host the panel contacts, the Cover Art Archive's and Deezer's
image hosts included, sees the network's public IP address, like any web
host.

### Apple's catalog search

Apple Music sends the store's own artist, album and title text, edition labels
such as `(Deluxe)` included, and MusicBrainz often lists such an album under
its plain name only. Apple's public catalog search lists it under the same
words. The panel asks it (`itunes.apple.com/search`) for songs in the United
States store, 25 results a page, first with the artist, the playing title and
the album, then with the artist and the album alone; a track without an album
is not searched there. A result counts only when its album name and its
artist, as track or album artist, equal the source's once normalized as
described below. An edition label such as `(Deluxe)` stays part of the album's
name; only a final remaster note, described below, is ignored. The result that
is the playing title supplies the cover. Without one, another track of the
album stands in, but only while every result of that album name shows one
album: another catalog entry of the name must carry the same release year, as
the explicit and clean versions of one album do. A page that shows two albums
of the name supplies no cover unless the playing title chooses, and for the
rest of that lookup only the playing title can.

The cover is Apple's own image from `is1` to `is5-ssl.mzstatic.com`, asked for
at 250 by 250 pixels, which Apple's server scales from the original; the panel
only fits it into the artwork area. Apple's hosts receive the client name
`BM83-CrowPanel/0.1` and no account, key, cookie or project address. The panel
makes at most 12 searches a minute; Apple
[documents](https://performance-partners.apple.com/resources/documentation/itunes-store-web-service-search-api/)
roughly 20, a figure it may change. A 403 or 429 reply, or three searches in
a row without a usable answer, leaves Apple alone for 10 minutes while the other
catalogs still answer, and one more failure after that wait starts another 10
minutes. A search that got no reply counts against Apple only when another
site replied in the same lookup, so an internet outage puts no hold on Apple.

Apple publishes [terms for this search](https://performance-partners.apple.com/search-api).
They let its album art be used to promote store content, near a store badge;
a private now-playing display without one is not that use as written. The
setting is the builder's choice. With `2` a lookup asks Apple's United States
store first, and a result that matches as described above, a store edition
such as `(Deluxe)` included, supplies Apple's own cover. Any other cover comes
from the other catalogs and can differ from the one the source's player
shows, and some tracks get none. `0` never contacts Apple.

### MusicBrainz and the Cover Art Archive

The CrowPanel searches MusicBrainz using artist and album; when the source
omits the album, it can use artist and track title instead. A sufficiently
high search score alone is not accepted: normalized names must match and
the candidates must identify one release group. Album/track comparison permits
an omitted in-word apostrophe, such as `Dreams` versus `Dream's`. Artist identity
remains strict: an exact normalized match may use MusicBrainz's credited name,
canonical name or reported aliases for the same single credited artist. Fuzzy
name similarity and aliases belonging to another artist are not accepted.
Aliases affect lookup only; the source's displayed metadata stays unchanged.
When an album and a single, EP or other release of one name are all accepted,
the one studio Album, or the release type the source's label names, decides;
two of them stay ambiguous. A result whose secondary release types are not
sent as a list is passed over, since it may be a live set, a remix album or a
compilation. A result page cut short at eight entries decides only when its
last score is already below the acceptance floor and every score on it can be
read. Only a complete successful empty album search permits one
bounded fallback query, followed by the same identity and uniqueness checks.
Apple Music's trailing album labels ` - EP` and ` - Single` can match an
unlabelled catalog title only when its release type also matches. Store
packaging labels are looked past as well: up to two trailing groups in
parentheses or brackets made only of edition words, such as `(Deluxe)`,
`[Bonus Track Version]` or `(20th Anniversary)`, let an Album or EP of the base
title with no secondary release type match, because one release group covers
every edition of an album; the fallback then asks for the quoted base title.
The edition words are a closed list. Live, acoustic, remix, demo,
instrumental, mono, stereo and soundtrack labels stay part of the album's
name. Literal full titles and genuine hyphens are preserved. An album name or
track title loses no label except a final remaster note: `Remaster` or
`Remastered`, alone or with a year from 1900 to 2099, after ` - ` or in a last
pair of parentheses or brackets, as in `Abbey Road - Remastered 2009` or
`Song (2011 Remaster)`. Every catalog's album and title comparison, and the
SD cache key, ignore that note. `Song (Remastered Version)` or
`Song (2011 Remastered Live)` keeps its label.
A busy MusicBrainz (HTTP 503) is asked again inside the same lookup, at most
twice, after the delay it names held to one to five seconds (two when it names
none), and not when that would leave under 15 seconds of the 45-second
lookup. Every host but Apple's receives the contact User-Agent that
MusicBrainz asks clients for, with at least 1.1 seconds between requests.
The matching cover is fetched from the Cover Art
Archive's `front-250` endpoint, decoded as JPEG and fitted into the artwork
area. When MusicBrainz identifies an album but Cover Art Archive returns no
cover (HTTP 404), the worker also searches Deezer for that exact artist and
album. It accepts only one matching album identity and never substitutes
live/deluxe versions or another artist. This second provider requires album
metadata; title-only searches keep the existing MusicBrainz/CAA path. Network
and TLS failures on that path remain retryable rather than triggering Deezer.
Deezer's medium JPEG is tried first; if its encoding is unsupported, the worker
tries the provider's canonical smaller thumbnail once. No audio is downloaded.

A background worker owns network requests, decoding and SD operations;
LVGL updates remain in the main task. Lookup failures, missing artwork,
unavailable Wi-Fi, invalid network time or TLS errors leave the placeholder
and do not change the metadata, playback clock or control backend. New
track requests retire old artwork results. Requests use verified HTTPS,
bounded responses and rate limiting; a reply that stops arriving for 10
seconds is abandoned. TLS fetching requires network time
and the explicit maintained CA bundle; there is no insecure fallback.
Provider references, trust-store regeneration and third-party notices are
in [lib/artwork_trust/README.md](lib/artwork_trust/README.md).
Temporary network failures display `Retrying artwork...` while the worker
retries automatically after one minute, then after two and four minutes and
every five minutes after that, until another track arrives. Rapid track
changes retain the
controller's required metadata refresh until the existing AVRCP throttle and
stream-start quiet window permit it; they must not discard that refresh and
leave the CrowPanel without track details or a cover until another track event.

### Where a result is kept

A cover or a miss is normally kept on the SD card for the artist and album
name, so every title of the album finds it. An artist can have two albums of
one name, as Weezer has, and a cover chosen by the playing title must then not
be shown for the other album's titles. Such a result is kept for the album
name and the playing title only:

- when one of Apple's catalog pages in the lookup showed two albums of the
  name: the cover or the miss, whichever catalog answered;
- when the cover came from Apple's catalog, unless Apple shows that the album
  is the only one of its name. Once the cover is on screen the panel asks
  Apple for the artist's albums of that name. A list that names any album of
  that name decides by itself, even when it leaves the cover's own album out:
  an album of another year than the cover's is a second album, and another
  entry of the same year, as the explicit and clean versions of one album
  are, is not. Only when the list names no album of that name do the album's
  songs, asked for without a title, decide. A question that cannot be asked
  or answered proves nothing, and the cover is then kept for the title.

Any other result is kept for the album name. MusicBrainz chooses one release
group without reading the title, so its covers and misses, including a miss
because it found two albums of the name itself, are kept for the album name
unless one of Apple's pages in the same lookup showed two albums of the name.
A track that comes without an album is kept for its title. A track without a
title has no record of the second kind, and such a result is not kept. Nor is
a result kept when its lookup is retired before the panel starts to write it.
Another track retires it, and so does the panel when it prepares to sleep or
pauses artwork work while the setup utility transfers the Wi-Fi profile over
USB. A question to Apple that is still under way is then cut short, and
nothing is written for that lookup.

### SD cache

The existing SD card is mounted over the board's SPI connection (SCK 12,
MISO 13, MOSI 11, CS 10). The firmware never formats the card. Its cache
uses only `/bm83-artwork/aw-<SHA256>.*`; unrelated files and directories
are preserved. The cache is bounded to 64 entries and 8 MiB, with the least
recently used entries evicted as needed; a folder that another build left
with more entries is brought back within the bound by the next store.
Positive cached covers can be displayed offline, including before time
synchronization. A missing or unwritable card disables persistent caching;
an online cover can still be displayed.

A miss is kept for 24 hours when network time is available, and for 5
minutes when Apple's catalog was being left alone during the lookup, so the
album is asked about again soon after Apple is back. Without synchronized
time a miss is retried. A miss names the catalogs its build asks, not the ones
its lookup reached: a miss found while Apple was being left alone still names
Apple. It counts only in a build that asks the same catalogs, in either order,
so a build with Apple's catalog asks Apple about an album that a build without
it missed, and a build without it looks up again an album that a build with
it missed.

The record format is `BMART008`. It keeps the layout of the earlier formats
and their SHA256 key for an artist and album name; a record kept for one title
has a second key that adds the title. Misses of earlier formats are looked up
again, so an older miss cannot hide artwork that newer matching rules find.
MusicBrainz covers of earlier formats remain usable offline, keeping their
SHA256 filenames and verified release-group IDs; migration does not rename
covers or touch unrelated files. A cover's stored identity is its MusicBrainz
release-group ID or, from format 7, `apple:<collection id>`. An Apple cover
kept in format 7 is looked up once more, because that format kept it for the
album name without the second-album check. A build without Apple's catalog
never shows an Apple cover. It looks the album up itself and keeps its result
for the album name, never for the name and one title, so that result replaces
an Apple cover kept for the name. An Apple cover kept for one title is not
replaced: it stays on the card unused until it is evicted, and a build with
Apple's catalog shows it again.

An older build ignores records of a newer format. When it starts, it removes
their images but leaves the records, and what it finds itself it keeps for
the album name in its own format, replacing this build's record for that
name. Back on this build, a cover whose image is gone is looked up again,
except that one kept for a single title gives way to a record for the album
name when there is one. This build's misses still count until they expire.
An album the older build looked up keeps that build's result, like any record
of an earlier format: its MusicBrainz cover is shown without a lookup, even in
a build that asks Apple's catalog first, and its miss is looked up again.

Successfully decoded Deezer covers use this same bounded SD cache;
returning to an album needs no computer, provider account or runtime helper.
Deezer API content is used for this private, noncommercial unit under its
[developer terms](https://developers.deezer.com/termsofuse) and
[firmware guidelines](https://developers.deezer.com/guidelines).

### One-time Wi-Fi setup

Both boards have one 2.4 GHz radio shared by Wi-Fi and ESP-NOW. They must
join the **same BSSID**, not merely the same SSID: two mesh access points
can share a name while using different channels. Enterprise Wi-Fi is not
supported. Router channel changes can be followed by rejoining the saved
BSSID; replacing the AP requires enrollment again.

1. Install the artwork-capable firmware on both boards and connect both
   boards to a macOS or Linux setup computer by USB. The utility requires
   POSIX private-file permissions and checks support before changing anything.
   This enrollment-host requirement does not restrict Windows playback after setup.
   Windows remains a supported playback source without a runtime helper.
   Pause playback for setup, which
   briefly restarts the audio controller. Ensure its writable `CIRCUITPY`
   volume is mounted and Python with `pyserial` is available.
   **Known runtime exception:** the evaluated controller's CircuitPython
   `10.3.1-dirty` build faults during VM teardown. The utility below still uses
   Ctrl-D; do not run it unmodified on that device. Follow the
   [controller recovery safeguards](../../docs/guides/deployment.md#optional-universe-badge-receiver)
   and first check whether recovery restores the existing link. A fresh
   playback snapshot proves the control link, not artwork Wi-Fi or the screen.
2. Close serial monitors and captures. From the repository root, start the
   one-time utility with a **new** private rollback directory:

   ```sh
   python3 tools/provision_artwork_wifi.py --volume /Volumes/CIRCUITPY --output /private/tmp/bm83-artwork-setup
   ```

   Adjust the volume and output paths for the host. If necessary, identify
   the devices with `--controller-serial` and `--crow-port`; the utility
   requires exactly one matching controller (`303A:7003`) and CrowPanel
   CH340 (`1A86:7523`).
3. Open **Settings → Wi-Fi / Artwork**, select **Scan**, choose the desired
   2.4 GHz access point, enter its password and press **Save**. Save stages
   a pending profile; it does not immediately switch the live radio.
4. The utility transfers the profile over physical USB, joins the
   controller, trial-joins the CrowPanel, verifies fresh ESP-NOW snapshots
   and commits the panel's profile. Resume playback after it reports
   success. Disconnecting the computer afterward is supported; the utility
   is not a runtime helper.

Credentials are stored locally in CrowPanel NVS and the controller's
`.artwork_wifi.json`; these stores are not encrypted at rest. The utility
does not print credentials, and its host rollback directory/files use
private permissions. Keep that directory private. The USB profile response
contains credentials, so do not record the setup serial stream or publish
its raw contents. Profiles are not transferred through ESP-NOW.

Before a commit is sent, a failed setup restores the previous controller
profile and aborts the panel's trial; a trial also times out automatically.
Commit requests are retried with the same session nonce to recover a lost
acknowledgment. If the final commit acknowledgment remains unconfirmed,
the utility records that outcome and retains the new controller profile:
the panel may already have committed. Do not restore just one board in
that state. Check the on-panel connection and live metadata, then repeat
the complete two-board enrollment with a new private output directory if
needed. Loss of power between the two devices' writes cannot be made atomic.

Wi-Fi association and scans share radio time with ESP-NOW. The firmware
prioritizes the audio-unit link, so a failed connection can temporarily leave
artwork offline while local discovery restores controls. A returning validated
peer allows the bounded local recovery described above; **Retry both** remains
the manual option after those attempts are exhausted. Cached art remains useful
offline; the text/time link still depends on fresh BM83 source data.

### Verification status

The installed metadata/clock baseline has actual iPhone and Windows
verification, including displayed track details and advancing time.
iPhone pause/resume, Next and source-side seek passed. The latest Windows
clock-motion, spacing and EQ changes were also confirmed on the hardware;
a paused clock remained fixed in the recorded telemetry.

The artwork revision is installed on the actual ESP32-S3 boards. Two-board
Wi-Fi enrollment, SD mounting, a verified HTTPS cover download and positive
SD-cache reads passed. The user confirmed the correct cover, a stationary
paused clock, CrowPanel pause/resume and source-side seeking with the Windows
Apple Music web player. Telemetry confirms `ready cache=1 sd=1` on returning
to the album and a held displayed clock despite increasing raw paused samples.
The user also confirmed iPhone covers, metadata, clocks, CrowPanel pause/resume
and Next, and source-side seeking. Both displays followed all four checks.
The final punctuation correction downloaded the correct Chimp Spanner cover
on the actual panel. The user then confirmed that both the Chimp Spanner and
Sithu Aye covers appeared correctly and returned promptly when switching
between the new and previously saved albums.
The typed release-label correction also found Plini's `Sunhead` cover from
Apple Music's `Sunhead - EP` metadata. The user confirmed the correct cover,
metadata, clocks and CrowPanel pause/resume on iPhone with that revision.
With the final controller and CrowPanel updates, the user confirmed that all
three covers—Sithu Aye's `Senpai III`, Chimp Spanner's `At the Dreams Edge`
and Plini's `Sunhead - EP`—returned correctly and promptly. The final Windows
web-player check also passed for artwork, metadata and clocks, including a
ten-second pause and resume. The final iPhone check included a five-second
pause and resume with correct Plini artwork and metadata.

The catalog revision adds Apple's search and the edition-name fallback. Fed
recorded replies for 53 albums, the firmware's own lookup code on a PC found
52 covers with Apple first, 52 with Apple after MusicBrainz, 40 with MusicBrainz
alone and 18 with the previous firmware. Every setting misses Prince's
`Purple Rain (Deluxe)`, which Apple lists under a longer album name credited
to Prince & The Revolution. On the panel, an Apple-first build downloaded
Deftones' `Diamond Eyes (Deluxe)` cover from Apple in about two seconds, and a
build without Apple found the same album through the edition-name fallback and
the Cover Art Archive. The user confirmed the cover on the panel. The final
build reports `catalogs=am cache=BMART008` at start-up and showed that cover
from the card after a restart; it has not yet looked up a new album on the
panel. The second-album check, Apple's 10-minute hold and the trimming of an
over-full cache folder are covered by host tests only.

The public host suite, real target build, production JPEG decoder and cache
compatibility checks pass. Battery sleep/wake with associated Wi-Fi, offline
cache display and unavailable-AP recovery still need dedicated hardware checks.
The SD mount disables formatting and all cache operations stay in its reserved
directory; the app-only flash preserves the saved Wi-Fi configuration.

## Build & flash

Identify the CrowPanel's current COM port from its CH340 (`1A86:7523`)
before uploading. The example uses the verified bench port `COM3`; replace
it if the panel's current port differs.

shell (PowerShell, B-Intel)
```
cd C:\Users\brian\Repos\BM83-ESP32-S3-Nextion\firmware\crowpanel-remote
pio run -t upload --upload-port COM3
```

- Flash from Windows, not WSL (COM access; old apt platformio is broken).
- Although `select_port.py` can select a single adapter automatically,
  explicitly specifying the verified port is recommended. If no CH340
  or multiple adapters are
  found, stop and identify the panel rather than relying on PlatformIO's
  fallback discovery. The audio board's native CircuitPython console
  uses a different VID:PID (`303A:7003`).
- Monitor: `pio device monitor -b 115200`. Logs go to both USB CDC and
  UART0, so the CH340 port always shows them.
- `platformio.ini` builds with `ARTWORK_APPLE_CATALOG=2`, Apple's catalog
  first; see [Automatic artwork](#automatic-artwork) for the other settings.
  The start-up line `[artwork] catalogs=am` confirms the setting on the panel.

## Restoring the solar firmware

shell (PowerShell, B-Intel)
```
cd C:\Users\brian\Repos\solar-monitor\firmware\crowpanel-hmi; pio run -t upload --upload-port COM3
```

(Needs that project's `include/config.h` filled in — see its README — and
the CH340's current COM number from Device Manager.)

## Battery and power

The panel keeps its solar-HMI battery setup: a 1S Li-ion cell on the XH
battery header, charged from USB by the onboard 4054A, and Brian's divider
`BAT+ → 100 k → IO17 → 100 k → GND` (calibrated ratio 2.485 in
`platformio.ini`). `battery.cpp`, ported from the solar HMI's
`hmi_battery.cpp`, reads it at 1 Hz: a 32-sample trimmed mean (reads that
collide with the radio on ADC2 are dropped), the 1S OCV curve, and a
rate-limited display. The header shows `98%  4.12 V`, with a bolt while
charging.

The detected supply picks the sleep policy:

| Supply | Screen dims after | Light sleep |
|---|---|---|
| USB, or not known yet | 10 min | never: a tap always wakes the screen |
| Battery | 2 min | after 10 min idle; press BOOT to wake |

- **Detection.** The charger's CHRG pin isn't wired on this board
  revision, so the supply is learned from plug/unplug voltage steps
  (≥ 40 mV between polls, or ≥ 40 mV over 15 s). The backlight switching
  moves the voltage too, so across a dim or wake only the step direction
  the load change could not cause is trusted.
- **Unknown at boot.** The remote runs USB timings until a step shows it's
  on battery. A remote reset while unplugged therefore stays on USB timings
  until the next plug/unplug, which costs battery but never strands it
  behind the BOOT button.
- **Light sleep** (battery only). Touch can't wake it (the GT911
  misbehaves across light sleep, see `power.h`), so press BOOT. After
  waking, touches are ignored until the finger lifts, so a phantom touch
  can't fire a button. Sleep waits for artwork/SD/network work to quiesce,
  then stops ESP-NOW and Wi-Fi. Manual light sleep does not preserve AP
  association. On wake the remote rebuilds the radio, awaits fresh track
  state and rejoins a previously enabled committed network; an offline
  profile remains in local control mode; an automatically paused committed
  profile retains its recovery budget and awaits new validated peer traffic
  after wake. Explicitly disabled networking stays disabled. This new
  artwork sleep/wake path still needs a battery hardware check.
  Plugging USB into a sleeping remote doesn't wake it; after BOOT it
  switches to USB timings from the voltage step.
- **Dim.** Tapping a dimmed screen only wakes it: the whole wake gesture
  is swallowed until the finger lifts, so no button can fire by accident.
- **Tuning.** The heartbeat logs `batt=<V>/<pct> supply=<usb|bat|?>`, and
  every supply change logs the rule and step that caused it.

## Paused playback position

The current Windows Apple Music **web player** test reports PAUSED over
Bluetooth while its raw position counter continues to increase. The browser
has not been identified. Earlier Windows PC testing did not establish which
player was in use.

When the source explicitly reports PAUSED, the CrowPanel holds the first valid
paused position across fresh snapshots for that track. It retains the raw
samples for diagnostics and does not invent a different playback status.
Resume, track invalidation/identity changes, controller sessions, transport
changes, unknown timing and snapshot expiry retire the hold. The earlier
handling of PLAYING with a genuinely frozen source clock remains in place.

A seek while paused is displayed on resume, consistent with the Nextion; an
advancing source counter alone cannot distinguish a real seek from this source
bug. Starting or reconnecting while the source is already paused cannot recover
the true pause point if that source counter is already wrong. Verification
therefore resumes playback first, then pauses again to establish a fresh anchor.
