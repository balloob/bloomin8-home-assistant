[![Open this repository in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=balloob&repository=bloomin8-home-assistant&category=integration)

# BLOOMIN8 E-Ink Canvas for Home Assistant (community fork)

Control your BLOOMIN8 frame over your local network with this fork of the [official integration](https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component). Use the included entities and actions to change what's shown on your frame via dashboards and automations. The built-in frame management interface allows uploading photos, creating local playlists and installing community ripple effects.

This integration uses Bluetooth to discover, set up and wake up your frame. To configure Bluetooth in Home Assistant, you will need a Bluetooth proxy like the [Home Assistant Connect AUX-2](https://www.home-assistant.io/connect/aux-2/) or [make your own](https://esphome.io/projects/?type=bluetooth).

**Known limitation:** playlists created in the app are not accessible via the integration.

<table><tr><td><img src="docs/library-desktop.png" alt="Desktop BLOOMIN8 Library with photos on the left and playlists on the right"></td></tr></table>

## Upstream progress

The goal for this fork is to be temporary. Work is in progress to upstream enhancements from this integration.

See the [integration quality checklist](custom_components/bloomin8_eink_canvas/quality_scale.yaml) for the rule-by-rule audit.

See the [firmware requests](docs/firmware-requests.md) for proposed changes to the frame itself.

### Pull requests from this fork

| Area | Change proposed for the official integration |
| --- | --- |
| Marketplace installation | Add a My Home Assistant button for the official repository. [#36][pr36] |
| Setup and reconfiguration | Keep submitted values after a connection failure. [#35][pr35] |
| Bluetooth discovery | Recognize frames whose proxy reports Device Information in Bluetooth service data. [#37][pr37] |
| Bluetooth wake during setup | Retry the Wi-Fi connection while the frame wakes. A separate fix validates the manually entered Bluetooth address in the official setup form. [Wake retry #39][pr39] · [Address validation #38][pr38] |
| Multi-frame controls | Send button presses, settings changes, and media commands to the selected frame. [#40][pr40] |
| Entity categories | Put Sleep, Whistle, and Clear Screen under Configuration. Put Battery, Storage, and Current Image under Diagnostics. [#41][pr41] |

### Features we want to upstream

| Area | What changes for users |
| --- | --- |
| Setup and options | Choose a nearby frame, configure its Wi-Fi over Bluetooth, and turn off its wake and sleep sounds. During Wi-Fi setup, Home Assistant can install the default ripple when BLOOMIN8 supplies one for the exact screen model. Adjust image orientation, fill, and background color in the integration options. |
| Admin Library | Manage galleries, upload and crop photos, edit local playlists, and play from a selected photo in the **BLOOMIN8** sidebar panel. Save edits to rename a playlist. Choose **Duplicate playlist** from its menu to make a copy. For time-of-day playlists, edit the schedule beside each photo. On supported frames, choose **Manage ripple effects…** from the Library menu to upload, select, or delete a refresh effect. The 28.5-inch and 10-inch models also offer ten community presets by Kyle Eckrich. The 10-inch set is untested. [Report 10-inch results](https://github.com/balloob/bloomin8-home-assistant/issues/4). |
| Media browser | Play a gallery photo on its own, or select a photo inside a local playlist to start the playlist at that position. You can also play the whole playlist or send a still from a Home Assistant camera or image entity. |
| Library cache | Browse saved photos and playlists and see dashboard artwork while the frame sleeps. The artwork and the Library follow the active playlist’s timing across restarts. **Active** marks the photo estimated from the playlist. Home Assistant checks the frame over Wi-Fi after an expected change in a long interval or after a Bluetooth wake. Use **Refresh info** on the device page to confirm the picture immediately. If the frame reports no deadline and none was saved, the timer starts with the current photo’s full duration. Confirm **Refresh library** to wake the frame if needed. The sync checks for external changes and reuses previews already saved. The frame can show a photo that its gallery list leaves out, such as one sent from the BLOOMIN8 app. Home Assistant downloads that photo for the artwork during a library refresh or after any read of an awake frame, without waking it. If the photo matches one in the Library, the media player’s `library_photo` attribute names it and the Library marks it **Now showing**. |
| Image uploads | Pick Home Assistant media, attach a file, or supply a URL. The Library converts HEIC and Live Photo stills in the browser. Home Assistant uses the resolution reported by the selected frame and fits the JPEG to its upload limit. |
| Device identity | The Bluetooth address identifies the frame across IP changes. Existing device and entity registrations migrate in place. [Related PR #31][pr31] |
| Bluetooth wake and presence | **Wake** keeps an online frame awake or wakes it over Bluetooth and waits for Wi-Fi. The Connectivity sensor can use Bluetooth sightings, including from a proxy added after IP setup. [Related PR #30][pr30] |
| Power saving | Review idle time and playlist intervals in **Battery optimizations**. Long syncs send a keep-alive near the idle deadline. Sleep and post-action status checks use Wi-Fi only. |
| Frame firmware | Home Assistant checks the BLOOMIN8 release catalog daily without waking the frame. The device page shows the installed and latest listed versions for 7.3-, 10-, 13.3-, and 28.5-inch frames. The screen model selects the correct release track, including the two 13.3-inch generations. Use the BLOOMIN8 app for installation. |
| Downloadable diagnostics | Get the frame logs, photo and playlist counts, per-playlist timing, and the active playlist and photo in one Home Assistant diagnostics report. |
| Device information | Find firmware and hardware details on the device page, free storage in MB under Diagnostics, and the current image in the media player’s title. |
| Automation controls | Use the frame’s buttons for device commands, select entities for sleep and wake settings, and the media player’s **Next** action during local playlist or gallery playback. See the [changelog](CHANGELOG.md) for replacements for removed actions and sensors. |

The fork also includes the light and dark integration icons contributed by Frenck in [upstream PR #28][pr28].

[pr28]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/28
[pr30]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/30
[pr31]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/31
[pr35]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/35
[pr36]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/36
[pr37]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/37
[pr38]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/38
[pr39]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/39
[pr40]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/40
[pr41]: https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/pull/41

## Installation and configuration

Use the Marketplace badge above to download the integration. Restart Home Assistant, then open **Settings → Devices & services**. Select the discovered frame or choose **Add integration → BLOOMIN8 E-Ink Canvas**. With an awake frame on your network, you can also enter its IP address manually.

| Setup field | What to enter |
| --- | --- |
| Frame or IP address | Select the frame in range of a connectable Bluetooth proxy, or enter the awake frame’s local IP address. |
| Network name and password | For a new frame, select its Wi-Fi network or enter a hidden SSID. Home Assistant sends the credentials over Bluetooth. After the frame joins Wi-Fi, Home Assistant turns off scheduled upstream image pulls. |
| Device name | Optional. Leave it blank to keep the existing name. |
| Wake and sleep sounds | If the buzzer is enabled, choose whether to turn it off. |

On the integration entry, use **Reconfigure** to change the IP address. Open **Configure** to change these options:

| Option | Default | Effect |
| --- | --- | --- |
| Orientation | Portrait | Choose how the frame is mounted. |
| Image fill mode | Auto | Auto crops when the orientations match and adds a background otherwise. Cover always crops. Contain keeps the whole photo. |
| Background color | White | Choose white or black for the unused space in Contain mode. |
| Bluetooth presence | After first Bluetooth sighting | Choose when the Connectivity sensor uses Bluetooth sightings. Wake requests can use Bluetooth in any mode. |

To remove a frame, open its integration entry in **Settings → Devices & services** and select **⋮ → Delete**. Home Assistant removes its local cache. Photos and playlists stay on the frame. After removing the last entry, you can also remove the download from Marketplace and restart Home Assistant.

Home Assistant uses a bearer token for media-player artwork. Anyone who has a frame’s artwork URL can use its token to view any cached photo preview for that frame. Keep artwork URLs private.

## Image actions

Playing a photo from Home Assistant Media uploads it and requests display in the same operation. Home Assistant reduces JPEG quality when needed to fit the frame’s 4 MiB upload limit while preserving the crop and dimensions.

  * `bloomin8_eink_canvas.upload_image_url`: Choose **Upload image** to pick an image from Home Assistant media, upload a file, or enter a web URL. Select a destination gallery and whether to show the image immediately.
  * `bloomin8_eink_canvas.upload_image_data`: Upload base64-encoded image bytes, convert to JPEG, optionally process for screen.
  * `bloomin8_eink_canvas.upload_images_multi`: Upload several photos in one request. Home Assistant caches the gallery entries confirmed by the frame and builds thumbnails from the submitted images.
  * `bloomin8_eink_canvas.upload_dithered_image_data`: Show raw image data prepared for the frame. Reports wake and upload failures as action errors; HTTP acceptance does not confirm physical refresh. [BLOOMIN8 file format reference](https://bloomin8.readme.io/reference/post_image-dataupload).
  * `bloomin8_eink_canvas.delete_image`: Delete a specific image from a gallery.

Upload and delete actions require an administrator and an explicit frame target. You can target frame entities, devices, or areas. The default gallery is `default`.

BLOOMIN8 uses Home Assistant’s file and URL allowlists when it reads an image, including files and URLs returned by the media picker. Home Assistant includes configured media directories automatically. For picker uploads stored in the `image` directory under your Home Assistant configuration, add that directory to `allowlist_external_dirs`. For URL sources, allow the final URL or its prefix in `allowlist_external_urls`. [Home Assistant allowlist settings](https://www.home-assistant.io/integrations/homeassistant/#allowlist_external_dirs)

| Action | Parameters |
| --- | --- |
| Upload image | Choose `media` or `url`. Optional: `filename`, `gallery`, `show_now` (default true), and `process` (fit to screen, default true). |
| Upload image data | Supply `image_data` as base64 or a URL. The same optional filename, gallery, display, and processing settings apply. |
| Upload multiple images | Supply `images` as one object or a list. Each item takes a `url` or base64 `image_data` and an optional `filename`. Optional: `gallery`, `override` (replace existing files, default false), and `process` (default true). |
| Upload dithered image data | Supply a `filename` and base64 `dithered_image_data` prepared for the target frame. |
| Delete image | Supply the `filename` and optionally the `gallery`. |

Use a hyphen or underscore when creating or renaming a playlist. Home Assistant rejects spaces because the 28.5-inch frame on firmware 0.3.1 can list these names but cannot read or delete them through its local API. **Refresh library** keeps the other playlists available and identifies any it could not read.

If a photo upload is interrupted, use **Refresh library** before uploading it again. The frame can save an image before Home Assistant receives its filename.

After you reorder the active playlist, **Next photo** reloads the saved order and advances from the photo on the frame. If you removed that photo, playback starts at the first photo. The frame can display intermediate photos while it advances. You can browse and edit the playlist while **Next photo** runs.

To start a saved playlist from a dashboard or automation, target the frame’s media player:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.living_room
data:
  media_content_type: playlist
  media_content_id: "playlist:Family"
```

## Troubleshooting (When Things Go Wrong)

Choose **Download diagnostics** on the integration entry or frame device page. This can wake the frame. The JSON report includes log text under each filename, newest files first, up to 8 MiB in total. The report marks files it could only partly read or could not collect. Lines containing recognized credential or Wi-Fi name fields are redacted. Review the remaining text for network details before sharing.

**Canvas not responding?**

  * Are HA and the canvas on the same network? No VLAN weirdness?

**Image upload failed?**

  * Is the file path in Home Assistant correct?
  * It's an e-ink display, so high-contrast images look best.

**Status not updating?**
  * Make sure your device is awake.
  * The **Connectivity** binary sensor turns on after local API contact and off after a failed check or the idle timeout. With Bluetooth tracking, a recent successful Wi-Fi response keeps it available even when no scanner sees the frame. Without a positive idle timeout, that fallback lasts five minutes.
  * Restart the integration (or HA itself).

**Still stuck? Enable debug logs.** Add this to your `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.bloomin8_eink_canvas: debug
```

## Attribution

This fork is based on the [official BLOOMIN8 E-Ink Canvas integration for Home Assistant](https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component), released under the [MIT License](LICENSE).
