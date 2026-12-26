# BLOOMIN8 firmware requests

## Feature requests

### Set quiet hours for local playlists

Let users set a daily blackout period in local time. Skip playlist wakes during that period to save battery and resume playback afterward.

### Keep local playlist changes offline

Skip Wi-Fi when the frame wakes only to show the next local photo. Keep Bluetooth wake available for manual access.

In `GET /deviceInfo`, return a read-only boolean `next_wake_wifi` alongside `next_time`. Set it to `true` if the frame plans to start Wi-Fi at that wake. Set it to `false` for an offline change so Home Assistant can skip the connection attempt.

### Turn off Wi-Fi during a screen refresh

After the frame receives a photo and replies to the sender, let Wi-Fi turn off when the idle timer expires, even if the screen is still refreshing. Finish any pending network requests first.

### Let the display processor sleep during a refresh

Use light sleep while the display controller refreshes the screen. Wake the processor when the controller signals completion or when the next status check is due.

## Bugs

### Scheduled playlist changes can report the previous photo

On 28.5-inch firmware 0.3.4, start a local playlist with three hours per photo. Read `GET /deviceInfo` six seconds after Wi-Fi connects on each scheduled wake. We expected photos 2 and 3 on the first two wakes. The `image` field still showed photos 1 and 2.

Report the new photo when the frame accepts the change, or indicate that the change is pending.

## Fixed on the 28.5-inch frame in 0.3.4

- **Playlist names with spaces.** Verified reading and deleting an existing three-photo playlist through the local API.
- **Start at a selected photo.** Send the photo path in the `image` field of `POST /show` with `play_type=2`.
- **Edited playlist order.** Playback continues from the displayed photo in the saved order.
- **Next photo change.** During a local slideshow, `GET /deviceInfo` reports the change time in `next_time`.

See the [BLOOMIN8 release notes](https://support.bloomin8.com/hc/en-us/articles/13924709138831-Download-Firmware) for the firmware changes.
