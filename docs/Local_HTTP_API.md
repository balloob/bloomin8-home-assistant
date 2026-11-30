# Local HTTP API

The frame serves these routes at `http://{frame-ip}` on port 80. Paths are case-sensitive. Photo paths use the firmware spelling `/gallerys/`. For the requests the frame sends to a scheduling server, see the [scheduled upstream API](Schedule_Pull_API.md).

The route inventory comes from the 28.5-inch firmware image, version 0.3.1. **Live** means that method answered on a 28.5-inch frame on November 29, 2026. It does not establish support on other models or confirm every parameter. **Vendor** identifies a shape from the [OpenAPI specification](../openapi.yaml). **Client** identifies a shape used by the [Home Assistant integration](../custom_components/bloomin8_eink_canvas/api_client.py). **Firmware** identifies behavior or fields from the saved image. Examples use illustrative names and values.

## Device and playback

| Method and path | Request | Response or effect | Evidence |
| --- | --- | --- | --- |
| `GET /deviceInfo` | No parameters | JSON object with frame identity, battery percentage, screen dimensions, storage, settings, and playback state. See the example below. | Live, vendor |
| `GET /state` | No parameters | Task status, e.g. `{"status":100,"msg":"Ready"}`. | Live, vendor |
| `POST /settings` | JSON object with the settings to change. Vendor fields include `name` (string), `sleep_duration` and `max_idle` (seconds), and `idx_wake_sens` (integer). The client also sends `beep_on` (boolean). | HTTP 200 on success. | Vendor, client |
| `GET /whistle` | No parameters | HTTP 200. Keeps an awake frame active. | Live, vendor |
| `POST /sleep` | No parameters | Puts the frame to sleep. Vendor specifies HTTP 200. | Vendor |
| `GET /sleep` | No parameters documented | Alternate sleep route. Response unverified. | Firmware |
| `POST /reboot` | No parameters | Restarts the frame. Vendor specifies HTTP 200. | Vendor |
| `POST /clearScreen` | No parameters | Clears the display to white. Vendor specifies HTTP 200. | Vendor |
| `POST /show` | JSON object with `play_type` and the fields below | HTTP 200 when playback starts. | Live, vendor, client |
| `POST /showNext` | No parameters | Advances the active gallery or local playlist. The handler replies `OK`. | Live, vendor, firmware |
| `POST /stop` | Request fields unverified | Stops playback. Response shape unverified. | Firmware |

The following example shows selected fields from `GET /deviceInfo`.

```json
{
  "version": "0.3.1",
  "screen_model": "EL285TW2",
  "width": 2160,
  "height": 3060,
  "battery": 98,
  "play_type": 2,
  "playlist": "Morning",
  "image": "/gallerys/default/garden.jpg",
  "play_duration": 10800,
  "next_time": 0
}
```

`play_duration` is the current item's configured duration in seconds. In the live playlist test, `next_time` remained zero while the playlist advanced. The separate upstream alarm is available through `GET /upstream/pull_settings`.

| Playback mode | Example `POST /show` body |
| --- | --- |
| Single photo | `{"play_type":0,"image":"/gallerys/default/garden.jpg"}` |
| Gallery slideshow | `{"play_type":1,"gallery":"default","image":"garden.jpg","duration":10800}` |
| Local playlist | `{"play_type":2,"playlist":"Morning"}` |

The vendor lists optional `dither` values `0` (Floyd–Steinberg) and `1` (JJN). On the tested firmware, playlist playback starts at item zero even if the body includes an `image` path. Each subsequent `POST /showNext` advances one position and can render the intermediate photo.

## Photos and galleries

| Method and path | Request | Response or effect | Evidence |
| --- | --- | --- | --- |
| `GET /gallery/list` | No parameters | Array of gallery objects, e.g. `[{"name":"default"}]`. | Live, vendor |
| `GET /gallery` | Query `gallery_name`, `offset`, `limit`. The client also uses `full=1` and an optional `cursor`. | JSON page with `data` rows containing `name`, `size` in bytes, and `time`. Vendor pagination fields are `offset`, `limit`, and `total`. For cursor pagination, pass `cursor_next` as `cursor` while `more` is true. | Live, vendor, client |
| `PUT /gallery` | Query `name` | Creates an empty gallery. HTTP 200 on success. | Vendor, client |
| `DELETE /gallery` | Query `name` | Deletes the gallery and its contents. HTTP 200 on success. | Live, vendor |
| `GET /api/image` | Query `gallery` and `filename` | Image bytes. | Live |
| `GET /gallerys/{gallery}/{file}` | Gallery and filename in the path | Image bytes. | Live |
| `GET /image.jpg` | No parameters | Returned HTTP 404 on the tested frame. The gallery routes above returned images. | Live |
| `POST /upload` | Query `filename`, optional `gallery` (default `default`) and `show_now` (`0` or `1`). Multipart JPEG field `image`. | HTTP 200. A local upload returned the stored path. The client accepts a JSON `path` containing either the file path or a gallery directory ending in `/`. | Live upload, vendor, client |
| `POST /image/uploadMulti` | Optional query `gallery` and `override` (`1` to overwrite). Repeat the multipart field `images` for each JPEG and give each part a filename. | HTTP 200. The client reads per-file results such as `{"files":[{"status":"uploaded","path":"/gallerys/default/garden.jpg"}]}`. | Vendor, client |
| `POST /image/dataUpload` | Query `filename`. Multipart binary field `dithered_image` containing data packed for the panel. | Direct display upload. The live test through Home Assistant left the gallery listing and reported current photo unchanged. Physical pixel output was not checked. | Live through integration, vendor, client |
| `POST /image/delete` | Query `image` (filename) and optional `gallery` (default `default`) | Deletes the file. HTTP 200 on success. | Live, vendor |
| `GET /image/dither_config` | No parameters documented | Reads dithering settings. Firmware names include `dither`, `brightness`, `contrast`, and `saturation`. | Live route, firmware fields |
| `POST /image/dither_config` | JSON configuration object | Updates dithering settings. Accepted ranges and response shape are unverified. | Firmware |

## Playlists

| Method and path | Request | Response or effect | Evidence |
| --- | --- | --- | --- |
| `GET /playlist/list` | No parameters | Array of summaries, e.g. `[{"name":"Morning","time":1796000000}]`. | Live, vendor |
| `GET /playlist` | Query `name` | JSON playlist definition in the shape below. | Live, vendor |
| `PUT /playlist` | JSON playlist definition | Creates or replaces a local playlist. HTTP 200 on success. | Vendor, client |
| `DELETE /playlist` | Query `name` | Deletes the named playlist. HTTP 200 on success. | Vendor, client |

A duration playlist holds ordered photo paths and durations in seconds.

```json
{
  "name": "Morning",
  "type": "duration",
  "list": [
    {"name": "/gallerys/default/garden.jpg", "duration": 10800},
    {"name": "/gallerys/default/coast.jpg", "duration": 7200}
  ]
}
```

For a time-based playlist, use `"type":"time"`, a top-level `time_offset` in seconds, and a `time` on each item, e.g. `{"name":"/gallerys/default/garden.jpg","time":"08:00:00"}`.

## Upstream settings

| Method and path | Request | Response or effect | Evidence |
| --- | --- | --- | --- |
| `GET /upstream/pull_settings` | No parameters | JSON with the upstream URL, enable flag, token, and alarm time. | Live, vendor |
| `PUT /upstream/pull_settings` | JSON settings object | Changes the server or schedules the first pull. HTTP 200 with updated fields. | Live, vendor |
| `POST /upstream/pull_now` | Request fields unverified | Requests an immediate pull. Response shape unverified. | Firmware |

For the complete settings fields, timestamp formats, and server callbacks, see the [scheduled upstream API](Schedule_Pull_API.md).

## Refresh effects, logs, and maintenance

| Method and path | Request | Response or effect | Evidence |
| --- | --- | --- | --- |
| `GET /ripple/list` | No parameters | JSON object with `current` and `items`. The client reads each item's `name`. | Live, client |
| `PUT /ripple` | Query `name` supplies the stored effect name. For a raw `.bin`, use multipart field `file`. For gzip data, add query `encoding=gzip` and use multipart field `ripple`. | Stores the preset or replaces the existing preset with that name. The client expects HTTP 200. | Firmware, client |
| `PUT /ripple/current` | JSON `{"name":"Logo_Ripple"}` to select, or `{"name":null}` to disable | Changes the selected refresh effect. The client expects HTTP 200 for selection. | Firmware, client |
| `DELETE /ripple` | Query `name` | Removes the named preset. Response shape unverified. | Firmware |
| `GET /log/config` | No parameters documented | Logging configuration. The firmware names the fields `log_on` and `log_keep_days`. | Live route, firmware fields |
| `PUT /log/config` | JSON logging configuration | Updates logging and retention. Response shape unverified. | Firmware |
| `GET /log/list` | No parameters | JSON array of filenames, e.g. `["2026-11-29.log"]`. | Live, client |
| `GET /log/{YYYY-MM-DD}.log` | Filename in path | Contents of that day's log as text. | Live |
| `DELETE /log` | No filename documented | Clears stored logs. Firmware includes the message `all logs deleted`. | Firmware |
| `POST /restore` | Request fields unverified | Factory reset. Successful response shape unverified. | Firmware |
| `POST /update` | Multipart firmware package | The empty-body route check returned `{"status":"fail"}`. The firmware handler builds a result with `status`, `c5`, `p4`, and `n32`. Successful installation was not verified. | Live empty request, firmware |
| `POST /ripple/update` | Multipart display-controller update, field `update` | Updates the display controller firmware. Response shape unverified. | Firmware |
| `POST /waveform/update` | Display waveform data. Request fields unverified. | Writes the waveform partition. Response shape unverified. | Firmware |

A contributor verified ripple selection, upload, replacement, and deletion on a 28.5-inch frame running firmware 0.3.1. [Frame test report](https://github.com/balloobbot/bloomin8-home-assistant/pull/2)

The firmware route table also registers `OPTIONS` for 25 paths. An `OPTIONS` request answered in the live test. Per-path response headers were not recorded.
