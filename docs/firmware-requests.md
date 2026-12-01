# BLOOMIN8 firmware requests

## Bugs

### Read and delete playlist names with spaces

On the 28.5-inch frame running 0.3.1, a name with spaces works in the JSON bodies of `PUT /playlist` and `POST /show` and appears in `GET /playlist/list`. Reading it with either `%20` or `+` for a space returns 404. Deletion also fails. Please decode the name query parameter for both operations.

### Start a playlist at a specific photo

On the 28.5-inch frame running 0.3.1, `POST /show` with `play_type=2`, `playlist`, and `image` always starts at the first photo. Please honor the requested image. The current workaround is to call `/showNext` repeatedly, which can render intermediate photos.

### Use the saved order when advancing an edited playlist

On the 28.5-inch frame running 0.3.1, moving a photo into second place in the active playlist saved the new order, but `/showNext` went from the first photo to the third. Please use the updated list and advance from the displayed photo. Starting the playlist again reloads the saved order.

## Feature requests

### Report the time of the next photo change

On firmware 0.3.1, `GET /deviceInfo` returns `next_time=0` during playlist playback. Return the Unix timestamp of the next photo change and update it when the timer restarts. Reserve `0` for when no change is scheduled.

### Set quiet hours for local playlists

Let users set a daily blackout period in local time. Skip playlist wakes during that period to save battery and resume playback afterward.

### Make Wi-Fi optional on playlist wakes

Add an option to advance a local playlist with Wi-Fi off. The photos are already on the frame, so it could save battery on each scheduled change.
