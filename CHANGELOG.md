# Changelog

All notable changes to this project will be documented in this file.

The format is based on **[Keep a Changelog](https://keepachangelog.com/en/1.1.0/)**.
This project adheres to **[Semantic Versioning](https://semver.org/)**.

## [Unreleased]

- Folders with several hundred photos no longer time out when Home Assistant reads them. Library refreshes work again on these frames, and deleting a photo that is already gone from the frame removes it from the Library.
- Home Assistant notices when a frame joins Wi-Fi, including wakes it did not start. It restarts the local playlist timer and reads the frame 15 seconds later. An unexpected wake no longer leaves the active photo estimated until the next manual contact. This needs Home Assistant on the same network as the frame. Scheduled checks continue to work without it.
- The device page lists the frame’s Bluetooth and Wi-Fi addresses, so Home Assistant can match the frame with the same device in other integrations. When the frame gets a new IP address, Home Assistant confirms its identity and saves the address.
- The new **Last wake reason** sensor shows what woke the frame, based on the frame’s own log. Diagnostics include the reason for each check.
- Home Assistant checks for late Wi-Fi connections for up to 90 seconds after a scheduled playlist change. It waits 15 seconds after connecting because the frame can still report the previous photo. These checks do not wake the frame.
- **Manage folders** shows the photo count and up to five cached previews. Review them again before confirming deletion.
- Open Image Collection setup and the media browser without reloading Home Assistant. Back returns to the Library.
- Delete one photo at a time from its preview menu. Desktop previews place controls on each side of the photo to give it more height.
- Add a photo to an existing or new playlist during upload. The Library saves each upload in the default folder.
- Open **⋯ → Manage folders** to create, rename, or delete folders. The Library shows a folder filter only when the frame has multiple folders.
- Battery optimizations show a green check or red cross alongside each result. The active playlist appears as **Current playlist**.
- Closing a dialog keeps the Library in place. Page loads show a centered spinner, and the panel displays error messages from Home Assistant instead of `[object Object]`.
- Use **+** in the Library to upload a photo, create a playlist, or link an image collection. Linking or removing a shortcut leaves playback unchanged. Open a collection’s menu to edit it in Home Assistant’s media browser.
- Select **×** to close a Library dialog or **←** to return to the previous screen.
- Use the **Add photos** tile in new and existing playlists. **Remove photos** appears when the playlist contains photos.
- The Library shows the current photo, playlist, or collection in a black card. Select it to open the item. Playlist shortcuts have larger covers and keep their position during playback.
- On 28.5-inch firmware 0.3.4 or later, Home Assistant checks the active photo after the frame’s scheduled change. If Wi-Fi is unavailable, Home Assistant tracks playback locally without waking the frame. Diagnostics include the last ten scheduled checks.
- Adding a photo to a different gallery now opens its preview even when a gallery filter is active.
- Upload and delete actions require an administrator and a frame target. Direct file paths and URLs use Home Assistant’s allowlists. Wi-Fi setup identifies the Bluetooth recipient, and the integration verifies the frame before accepting a changed IP address.
- Dashboard artwork now appears for photos the frame shows but does not list, such as photos sent from the BLOOMIN8 app. If the frame falls asleep before Home Assistant caches the preview, Home Assistant tries one Bluetooth wake per confirmed photo change. When the photo matches a Library photo, the media player’s new `library_photo` attribute names it and the Library marks it **Now showing**.

### Image Collections

- Follow a Home Assistant Image Collection from the Library. Use Previous and Next in the media player to change the collection for all followers.
- Save collection photos to a gallery. The frame keeps up to 50 temporary photos for reuse.
- Swipe between photos in the viewer or use the arrows on desktop. On mobile, tap **Playlists ›** to see every playlist.

### Photo color profiles
- Uploads and previews convert photos with a compatible embedded ICC profile to sRGB.

### Playlist editor
- The editor shows a drag-to-reorder hint below photos in fixed-duration playlists.
- Switching to **Time of day** starts the first photo at 06:00 and spaces the others by their durations. Playlists longer than 18 hours fit proportionally between 06:00 and midnight.
- The active photo and dashboard artwork now follow timer restarts after a Bluetooth wake. Home Assistant checks the photo over Wi-Fi after long playlist intervals.
- On 28.5-inch frames with firmware 0.3.4 or later, playlist and gallery names can contain spaces and playback can start directly at a selected photo.
- Failed playlist saves and deletes now check the frame before updating the cache. Gallery and photo deletes also check for confirmed removal. One unreadable playlist no longer prevents a library sync.
- **Next photo** uses the new order after an edit. Home Assistant reloads the playlist on firmware that needs it.
- Open the editor or browse photos while **Next photo** runs. The Next button shows progress and prevents a second advance.
- Save updates the playlist when you change its name. Use **Duplicate playlist** in the view menu to create a separate copy.
- Editing keeps the playlist title, active photo, and grid in place. Edit the underlined title to name the playlist. Tap the timing below it to edit playback settings. Use **+** to add photos and **−** to select photos to remove.
- The Library photo preview toolbar has a play button to send the photo to the canvas and a list-plus button to add it to a playlist. Open the photo menu to delete the file. The active playlist shows a Next photo control beside its status.
- View and edit photos in a square grid. Time-of-day playlists show photos in chronological order. A photo moves to its new time when you finish editing the field. Remove a photo from its playlist in the preview, or delete the playlist from its menu.

### Ripple effects
- The Library menu shows that ripple effects are not supported on 13.3-inch frames.
- Install the Akemi and Home Assistant logo effects by Aircoookie on 28.5-inch and 10-inch frames. They follow **Display Orientation** when you install them.
- Community effects appear the right way up on 10-inch frames. Heart and Rain Curtain follow **Display Orientation** when you install them. To update an effect that is already on the frame, or after changing the orientation, delete it and install it again.
- Preview individual community effects on the full-screen ripple page. Both supported screen sizes share the locally stored animations.
- Install community presets by Kyle Eckrich on the 28.5-inch and 10-inch frames.
- Manage the frame’s refresh effects from the Library menu. Upload a raw or gzip-compressed effect, choose the active effect, or turn effects off.

### Wi-Fi setup
- Wi-Fi onboarding turns off scheduled upstream image pulls on the frame.

### Image actions and frame entities
- Image actions stay registered when a frame unloads and report failed or partial uploads to automations. Frame entity names, icons, and action errors use Home Assistant translations.
- New entries leave the last-update, network-name, and screen-resolution sensors disabled by default. Enable them on the device page when needed.

### Diagnostics
- Download current frame and library diagnostics with the frame’s log text in the same JSON file.

### Wake behavior
- Sleep and post-action status checks use Wi-Fi only. Concurrent first opens share the library index. Automatic playlist refresh attempts run at most once per day. Background preview work contacts the frame only when previews are missing.

### Playlists
- Update dashboard artwork and the Library photo from the cached playlist as it advances. Home Assistant restores the timer after a restart. The Library marks the photo selected by the timer as **Active**.
- Select a photo inside a media-browser playlist to start playback at that position and continue through the playlist.
- Add a photo to a local playlist from its Library or playlist preview. Time-of-day playlists ask when to show it.

### Battery optimizations
- The Library suggests a 10-second idle timeout and flags playlists with photo intervals under one hour. Green checks mark the minimum idle timeout, single-photo playback, or an active playlist with at least one hour per photo. Sync sends a keep-alive near the idle deadline.

### Frame firmware
- Install updates from Home Assistant on 28.5-inch frames running firmware 0.3.1 or later. Home Assistant verifies the package, checks all three components and restores the idle time after reboot.
- See the installed and latest listed firmware versions on the device page for all four frame sizes, including both 13.3-inch firmware tracks. Checking for an update leaves the frame asleep.

### Wake and library access
- Use **Wake** to keep a frame awake over Wi-Fi or wake it through Bluetooth. A Bluetooth wake reads the frame’s IP address and saves changes to the config entry. Existing Wake automations keep their entity ID. Change automations that press **Whistle** to press **Wake**.
- Opening a frame’s Library or media browser for the first time can wake it to build the cache.

### Gallery and playlist actions
- Gallery and playlist management now uses the Library and its WebSocket API. The integration no longer registers the gallery and playlist actions. To replace `show_playlist` in an automation, call `media_player.play_media` on the frame with `media_content_type: playlist` and `media_content_id: "playlist:Family"` for a playlist named Family.

### Bug fixes
- The frame’s media browser lists Home Assistant media sources next to its galleries and playlists. The BLOOMIN8 logo identifies the frame folders.
- The media player shows the active playlist name as its title. Automations can read the current photo path from `media_content_id`.
- Photos selected from a Home Assistant media source work in the media player and upload action without extra allowlist entries.
- Ripple previews loop while open and restart from the first frame when reopened.
- Clear Screen reports a missing acknowledgement. Batch uploads require a distinct confirmation for every photo.
- Skip raw dithered uploads when the frame is unreachable and report upload failures to the calling action.
- Play a still snapshot when a Home Assistant image entity is selected for display.
- Preserve the 2160 × 3060 panel resolution when processing uploads for the 28.5-inch frame.
- Get a still from the camera stream if a snapshot is unavailable. Report when the frame accepts an upload but cannot display it.

### Device identity
- Use the Bluetooth address to keep the device and its entities stable across host changes. Existing host-based registrations migrate in place when the address is known.
- Include local light and dark brand icons.

### Bluetooth presence
- The Connectivity sensor uses Bluetooth sightings after the first Bluetooth discovery. A proxy added after IP setup links to the existing frame by its Bluetooth address. You can override this in the integration options.

### Startup
- Show cached frame readings before checking Wi-Fi in the background.

### Scheduled wake updates
- Refresh frame status during a scheduled image pull. All entities use one coordinator snapshot and keep their last readings when the frame sleeps.

### Dashboard artwork
- Dashboard artwork and media browser thumbnails use saved previews, including after a Home Assistant restart. Individual uploads save a preview from the uploaded photo.

### Image uploads
- Use the selected frame’s reported resolution when preparing photos for upload.
- Batch uploads now save Library entries and generate previews from the submitted photos when the frame confirms the stored paths.
- Choose **Show pre-dithered file…** in the Library menu for instructions before selecting a file. Manual library refresh asks for confirmation because it can wake the frame.
- Preview, crop, and upload the still image from HEIC files and Live Photos in the Library.
- Report unreadable selections in Add photo and clear upload errors when the dialog closes.
- Retry the local photo preview if the browser cannot open its temporary file URL.
- The Library shows a spinner on the active button while an upload or another form action runs.
- Playing a photo from Home Assistant Media uploads the prepared JPEG and requests display in the same operation.
- Home Assistant lowers JPEG quality when needed to fit the frame's 4 MiB upload limit. It preserves the selected crop and dimensions.
- Pick an image from Home Assistant media or attach a file in the Upload image action.

### Media browser
- Playlist photo previews place **Play from this photo** above **Send to canvas** on the right, with **Delete photo** on the left.
- Select **Play from this photo** in a playlist preview to start the playlist and advance to that item. Home Assistant checks the current photo once when the frame accepts the last command or rejects a command.
- Playlist dialogs show three thumbnails per row for fewer than six photos and four for longer playlists, with fewer columns on narrow screens.
- Green badges in the Library mark the last photo and active local playlist reported by the frame.
- Swipe through gallery and playlist photo previews on mobile. Swipe right for the next photo and left for the previous one.
- Open frame galleries from the top level. The built-in gallery appears as Default gallery.
- Browse and play local playlists and their images. Home Assistant caches playlist information so you can browse it while the frame sleeps.
- Manage frame galleries, upload images, and edit and reorder playlists from the BLOOMIN8 sidebar panel.
- Browse cached photo previews and playlists while the frame sleeps. Use Refresh library to fetch changes from the frame.
- The media browser builds the library cache on first open and downloads previews in the background. Later browsing reads the saved library.
- Select a gallery in the Library to filter photos or select photos for deletion from Library actions. New playlist photos default to three hours.
- The panel syncs a frame's library on first open and shows a full-screen progress view during sync.
- Open a frame's Library to see playlist covers and photos. Select the frame name in the toolbar to switch frames.
- The Library shows Photos and all Playlists side by side on desktop. On mobile, Playlists scroll in one row above Photos, and View all opens a full-screen page. Each playlist row shows up to seven cached photos.
- Use Manage galleries to rename a gallery in Home Assistant or delete it from the frame.
- Add photos from the Library toolbar. Open Library actions to refresh the library.
- The panel retries missing photo previews. Use your browser or phone Back action to leave a dialog.
- Tap gallery photos to preview them before sending them to the canvas. Select photos in the playlist picker, then select Add. Edit photo durations in hours.
- New photo uploads default to Crop to fill canvas in the Library. Keep the original framing for already-edited photos.
- Drag and zoom to crop photos before uploading. Uploads open the photo preview with a temporary confirmation. The preview shows a spinner while sending and asks before deleting a photo.
- The panel uses the shadcn/ui Neutral theme and Geist typography in light and dark mode. The Library has compact toolbar controls and rounded photo tiles.
- Reorder playlist photos in a square grid and set one duration in hours. Select multiple photos to remove from a playlist.
- Show the battery percentage next to the frame name. Buttons use the same styles in the Library and its dialogs.
- Click outside an idle photo preview to close it. The preview stays open while sending or deleting a photo.
- Automatic preview retries use a frame that is already reachable. Refresh library and Retry preview can wake it.

### Device information
- Find Battery under Diagnostics. For automations that used the removed Current Image sensor, read the media player’s `media_content_id` attribute.
- Connectivity replaces the Device Info sensor. Update automations to use the new binary sensor. Bluetooth presence or recent successful Wi-Fi contact keeps the sensor available when Bluetooth tracking is enabled.
- Find the firmware version, board model, and serial number on the device page. The standalone Firmware Version sensor is removed.

### Frame controls
- Replace calls to the removed `update_settings` action with `select.select_option` on Sleep Duration, Max Idle Time, or Wake Sensitivity. Use one call per setting and choose a preset from the entity’s options.
- Replace the removed `show_next` action with `media_player.media_next_track`. Replace `sleep`, `reboot`, `clear_screen`, `whistle`, and `refresh_device_info` with `button.press` targeting the corresponding frame button.
- Find Wake (Bluetooth) under Configuration. Use `button.press` to wake the selected frame and wait for Wi-Fi before sending a local network request.
- The media player uses the device name. Use dedicated sensors and standard media player attributes in templates that used custom attributes. Integration messages are available in the Home Assistant log.
- Free storage appears under Diagnostics and reports a numeric measurement in MB. Update templates that parsed the old Storage state.
- Find Sleep, Whistle, and Clear Screen under Configuration on the device page.
- The media player offers Next track during playlist or gallery slideshow playback. Update automations that pressed the removed Next Image button.

### Frame setup
- Retry the local connection for up to 10 seconds while a selected frame wakes up.
- Show the frame name when confirming Bluetooth discovery.
- Discover frames whose Bluetooth proxy reports the Device Information UUID in service data.
- Request an active Bluetooth scan when setup opens. Select a frame to read its IP address through a proxy, or enter the address manually.
- Keep the reported IP address in the setup form if the frame fails to connect.
- Wake offline frames automatically through a Home Assistant Bluetooth proxy. An existing frame without a saved Bluetooth address learns it from its next device-info update. Use the frame app to change its name.
- Adjust image orientation, fill mode, and background color in the integration options. Existing image preferences carry over.
- Ask whether to turn off wake and sleep sounds during setup when the buzzer is on.
- Install and select the default BLOOMIN8 ripple effect during Wi-Fi setup for new frames.

## [1.7.0] - 2026-07-29

### Added
- **Persistent device info cache**: After a Home Assistant restart, cached sensor values (battery level, storage, etc.) are immediately available — even if the device is asleep. Previously, all sensors showed "unavailable" until the device woke up.
- New diagnostic sensor **"Last Update"**: Shows the datetime of the last successful device info fetch. Useful for battery-powered devices that are often offline/asleep.
- New "Sleep" button entity to put the device into sleep mode directly from the UI.
- New services to send images to the Canvas:
	- `upload_image_url` (download from URL, optional processing, upload, optional show_now)
	- `upload_image_data` (base64 image bytes, optional processing, upload, optional show_now)
	- `upload_dithered_image_data` (base64 raw dithered payload upload)
- New config option `ble_auto_wake` (default: off) to auto-wake the device via BLE before HTTP API calls.
- API client support for additional Image APIs:
	- `/image/uploadMulti`
	- `/image/dataUpload`
	- `/image/delete`

- New services to expose additional Bloomin8 API features:
	- `upload_images_multi` (batch upload via `/image/uploadMulti`)
	- `list_galleries` (list galleries via `/gallery/list`)
	- `list_playlists` (list playlists via `/playlist/list`)
	- `get_playlist` (fetch a playlist via `/playlist?name=...`)
- BLE device selection dropdown in the config flow (uses Home Assistant Bluetooth discoveries).
- Bluetooth discovery flow support (`async_step_bluetooth`) to prefill the BLE address when the device is discovered.
- Discovery UX: show the discovered Bluetooth MAC address in Home Assistant's "Discovered" device list.
- Config flow: new setup option **"Discover (mDNS)"** (browses generic mDNS `_http._tcp` and verifies candidates via `GET /deviceInfo`; filters by signature and requires `sn` + `bt_mac`).
- Optional Bluetooth wake button (BLE) when a Bluetooth MAC address is configured (Sourced from https://github.com/mistrsoft/bloomin8_bt_wake)
- Automatic device info refresh after BLE wake button press (with short 5s timeout).
- Automatic device info refresh after state-changing actions (`show_next`, `clear_screen`, `whistle`, `upload_images_multi`, `upload_dithered_image_data`, `update_settings`, `show_playlist`).

### Changed
- Coordinator uses `always_update=False` to reduce unnecessary entity updates when data hasn't changed.
- Entities (sensors, selects, text) now show the last known cached value when the device is offline/asleep instead of becoming "unavailable". This provides a better user experience for battery-powered devices that sleep for hours or days.
- When `ble_auto_wake` is enabled and a BLE MAC is configured, the integration will attempt a best-effort BLE wake and wait for the device to come online before sending HTTP commands.
- Wake behavior is now centralized and supports an "auto" mode: `wake=None` means "only wake when BLE auto-wake is enabled and a MAC is configured" (battery-safe by default, reliable for UI actions when explicitly enabled).
- Default behavior now avoids periodic `/deviceInfo` polling so the Canvas can sleep.
- When polling is disabled, entities update from cached runtime data after a manual refresh (service/button).
- Config flow: if a BLE address is configured, send a BLE wake signal and wait ~10 seconds before validating the IP connection.
- Config flow: use `/deviceInfo.sn` as stable identity (config entry unique_id) when available; store normalized `/deviceInfo.bt_mac` as Bluetooth MAC for future BLE wake when Home Assistant Bluetooth is available.
- `manifest.json`: declare Bluetooth discovery matcher for Bloomin8 service UUID.
- Internals: centralize `/deviceInfo` fetching via a shared `DataUpdateCoordinator` to avoid one HTTP call per entity.
- Internals: sensors and the media player consume coordinator snapshots; action-driven operations can push a fresh snapshot to update entities immediately.
- Media Player: album art / current image is now served via Home Assistant's media player proxy (and cached briefly in-memory) so dashboards/clients don't repeatedly fetch the image directly from the device and prevent auto-sleep.
- Internals: add an API helper to fetch raw image bytes (`get_image_bytes`) used by the media player proxy path.
- Diagnostic "Device Info" sensor no longer performs network I/O; it infers "Online" vs "Asleep (assumed)" from the age of the last successful snapshot vs `max_idle`.
- Reachability checks no longer use HTTP requests (which can reset `max_idle`); a short TCP connect probe is used instead to avoid keeping the device awake.
- Media Player: removed TURN_ON/TURN_OFF capability so dashboards no longer show a misleading "Off" control.

### Fixed
- Translation file consistency/valid JSON for new config field labels.
- `sensor.bloomin8_e_ink_canvas_last_update` is now restored across Home Assistant restarts (falls back to HA's restore state if the coordinator cache has no timestamp yet).
- Home Assistant thread-safety violations (callbacks now use thread-safe helpers like `schedule_update_ha_state` and `dispatcher_send`).
- External settings changes now reflect correctly after "Refresh Info": select/text entities force a refresh so updated `sleep_duration`, `max_idle`, and `idx_wake_sens` values are pulled from the latest cached `/deviceInfo` snapshot.
- `media_source` compatibility with newer Home Assistant versions (removed deprecated `local_source.LocalSource(...)` initialization).
- `media_source` browsing compatibility across Home Assistant versions (handle `generate_media_source_id()` signature differences).
- Media Player: accept Home Assistant's `MediaType.IMAGE` ("image") in content-type filtering (in addition to MIME types like `image/png`).
- Media Browser: thumbnails are now served via Home Assistant's proxy endpoint and cached in-memory (battery-friendly and works via remote access; avoids direct device fetches).
- `media_source`: provide a proper Media Source provider for Canvas galleries (devices → galleries → images), instead of a non-browsable stub.
- Media Browser: when browsing "Home Assistant Media" from the Canvas media player, provider browsing is filtered to images where supported.
- Media Browser: Canvas Media Source galleries now include thumbnail previews served via a Home Assistant proxy endpoint (cached, wake=False).
- Image upload robustness: use proper query `params` instead of manually building query strings (avoids HTTP/client parsing issues such as duplicate `Content-Length`).
- Work around device firmware returning invalid HTTP response headers (e.g., duplicate `Content-Length`) by falling back to a lenient raw-socket upload for `/upload`.
- BLE wake reliability: prefer `bleak_retry_connector.establish_connection` when available.
- BLE discovery/wake robustness across firmware variants: match additional BLE service UUID `0xFFF0` and try wake writes against both characteristic UUIDs (`0xF001` and `0xFFF1`); config flow BLE device filtering no longer relies on generic name substrings.
- BLE wake UX: hide BLE config fields and do not create the "Wake (Bluetooth)" button when Home Assistant has no Bluetooth / no connectable BLE proxy available.
- Reduce redundant `/deviceInfo` calls by sharing a single coordinator snapshot across entities.
- Increase `clear_screen` timeout from 10s to 30s (E-Ink display refresh takes ~15-20s).
- Polling: device offline/asleep now logs as INFO (throttled) instead of ERROR.
- Services now support device targeting via Home Assistant's `target` selector — when multiple Canvas devices are registered, you can specify which device(s) to control.
- Improve troubleshooting for sleep/battery issues: add targeted DEBUG logs when requests are skipped because the device is offline/asleep (wake=False), when media images are served from cache vs fetched, and BLE auto-wake connect/write/disconnect timing.
- BLE wake reliability: avoid potentially "sticky" BLE proxy connections by timing out response-required GATT writes and falling back to writes without response; add a disconnect timeout so the connection is released promptly.
- BLE wake reliability: send the wake signal as a short pulse (0x01 then 0x00), matching observed behavior. https://github.com/mistrsoft/bloomin8_bt_wake/issues/1#issuecomment-3694216426
- BLE wake button: post-wake refresh now retries and uses a wake-enabled `/deviceInfo` request to avoid being skipped while Wi‑Fi is still coming up.
- BLE wake UX: reduce noisy debug stack traces on the first post-wake `/deviceInfo` probe (common while Wi‑Fi/HTTP is still coming up), and avoid duplicate coordinator "Manually updated" logs by skipping identical snapshot pushes.
- Device Info sensor: after manual refresh / BLE wake updates pushed into the coordinator, the coordinator is now correctly marked as successful so "Asleep (assumed)" does not linger from a previous failed refresh.
- Config flow discovery: suppress ERROR logs for expected 404/HTML responses from non-Bloomin8 devices found via generic mDNS `_http._tcp` browsing; these probe failures are now logged at DEBUG only.

## [1.6.0] 

### Added
- Initial release of the integration (HTTP/IP-based control, services, entities).

[1.7.0]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/compare/v1.6.0...HEAD
[1.6.0]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/releases/tag/v1.6.0
