# Scheduled upstream API

The frame calls your server to get a photo and the time of its next pull. In a successful cycle, the frame calls `GET /eink_pull`, downloads the returned image URL, then calls `GET /eink_signal` with the result. A local playlist has its own playback timer. See the [local HTTP API](Local_HTTP_API.md) for playlist commands.

**Live** observations below come from a LAN server and one 28.5-inch frame running firmware 0.3.1 on November 29, 2026. **Vendor** behavior comes from the manufacturer's [scheduled pull guide, including server examples and troubleshooting](https://github.com/ARPOBOT-BLOOMIN8/eink_canvas_home_assistant_component/blob/65742327efab652e8438171010d2c4d61f96502d/docs/Schedule_Pull_API.md). Hostnames, identifiers, tokens, and dates in the examples are illustrative.

## Configure the frame

### `PUT /upstream/pull_settings` on the frame

Send a JSON object to the frame on port 80. Each field is optional. To start scheduled pulling, choose a first `cron_time` in the future according to the frame's clock.

```http
PUT /upstream/pull_settings HTTP/1.1
Host: frame.example
Content-Type: application/json

{
  "upstream_on": true,
  "upstream_url": "http://photos.example:8765/b8",
  "token": "example-token",
  "cron_time": "2030-06-01T08:00:00Z"
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `upstream_on` | boolean | Enables scheduled pulls. Send `{"upstream_on":false}` to disable them. |
| `upstream_url` | string | Base URL of your scheduling server. The frame appends `/eink_pull` and `/eink_signal` after any path segments. Use a base such as `http://photos.example:8765/b8` to serve both callbacks under `/b8/`. |
| `token` | string | Value the frame sends in the `X-Access-Token` header. |
| `cron_time` | string | First pull time in UTC ISO 8601 format, ending in `Z`. |

**Live.** A PUT with all four fields returned HTTP 200 and echoed the updated settings. Plain HTTP, a non-default port, and the `/b8` path prefix worked. The frame woke shortly before the scheduled time and sent the pull at that time.

### `GET /upstream/pull_settings` on the frame

No parameters. The response is a JSON object. `time` is the frame's current Unix time in seconds. `next_cron_time` is the stored alarm in Unix seconds. `pre_image` holds the previous upstream image URL.

```json
{
  "upstream_on": true,
  "upstream_url": "http://photos.example:8765/b8",
  "token": "example-token",
  "next_cron_time": 1906531200,
  "pre_image": "",
  "time": 1906531100
}
```

## Serve a scheduled pull

### `GET {base}/eink_pull`

**Live.** The request below uses the observed path, query parameters, and headers.

```http
GET /b8/eink_pull?device_id=FRAME_SERIAL&pull_id=11111111-2222-4333-8444-555555555555&cron_time=2030-06-01T08:00:00Z&battery=98 HTTP/1.1
Host: photos.example:8765
User-Agent: ESP32 HTTP Client/1.0
X-Access-Token: example-token
```

| Query parameter | Value |
| --- | --- |
| `device_id` | Frame serial number. |
| `pull_id` | UUID for this pull. The frame repeats it in the signal request. |
| `cron_time` | Scheduled time for the **current** pull, in UTC. |
| `battery` | Battery percentage as an integer. |

**Vendor.** Return HTTP **200 OK** with `Content-Type: application/json` for both image and no-image replies. The JSON `status` describes the outcome. Include `data.next_cron_time` in every reply. Set it to a **future UTC timestamp** to schedule the next pull. The server chooses a new absolute time on each cycle.

| Outcome | Example JSON body |
| --- | --- |
| Show an image and schedule another pull (vendor) | `{"status":200,"type":"SHOW","message":"Photo ready","data":{"image_url":"http://photos.example:8765/img/photo_P.jpg","next_cron_time":"2030-06-01T11:00:00Z"}}` |
| Keep the current image and check later (vendor) | `{"status":204,"message":"No new photo","data":{"next_cron_time":"2030-06-01T11:00:00Z"}}` |
| Show an image and end the schedule (live) | `{"status":200,"type":"SHOW","message":"Photo ready","data":{"image_url":"http://photos.example:8765/img/photo.jpg","next_cron_time":null}}` |

The vendor also lists `type:"RECOVER"` to restore the default image. The live test exercised `SHOW` only.

**Ending the schedule.** The vendor defines `null` and `"1970-01-01T00:00:00Z"` as end-of-schedule values. With `null`, the tested frame downloaded the final image, sent a success signal, and logged the epoch. A subsequent settings read still showed `upstream_on:true` and the previous numeric `next_cron_time`. The test did not establish when the frame would next wake. To disable pulling explicitly, PUT `{"upstream_on":false}`. To restart it, send `upstream_on:true` with a new future `cron_time` while the frame is awake.

### `GET {image_url}`

**Live.** The frame fetched the absolute URL supplied in `data.image_url`. In the test, the callback was under `/b8/` and the image was at `/img/photo.jpg`. The download carried the same `User-Agent` and `X-Access-Token` headers as the callbacks. Choose the image host with that header in mind.

The server returned a 1,998,919-byte, 2160 × 3060 JPEG. The frame created the `upstream` gallery, saved `/gallerys/upstream/photo.jpg`, and reported that path in `/deviceInfo.image`. The existing playlist name and `play_type:2` stayed in device info. Whether its playlist timer continued was not established.

**Vendor.** Serve a baseline, 8-bit RGB JPEG at the frame's resolution. Return the bytes directly with HTTP 200, `Content-Type: image/jpeg`, and an accurate `Content-Length`. Omit transfer chunking and content compression. The vendor specifies portrait pixel order and filename suffixes `_P.jpg` for portrait and `_L.jpg` for landscape. The live 28.5-inch test also succeeded with the plain filename `photo.jpg`.

### `GET {base}/eink_signal`

**Live.** After the JPEG download, the frame called the second path under the configured prefix. The request carried the same two headers and the original pull UUID.

```http
GET /b8/eink_signal?pull_id=11111111-2222-4333-8444-555555555555&success=1 HTTP/1.1
Host: photos.example:8765
User-Agent: ESP32 HTTP Client/1.0
X-Access-Token: example-token
```

**Vendor.** The feedback endpoint is optional. `success=1` means success and `success=0` means failure. A download or decode failure can also produce no signal. A server that implements the endpoint can acknowledge it with HTTP 200 and a JSON body such as `{"status":200,"message":"Feedback recorded"}`. Schedule the next pull in the earlier `/eink_pull` reply.
