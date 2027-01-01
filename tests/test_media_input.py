import asyncio
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from PIL import ExifTags, Image, ImageCms, ImageOps, UnidentifiedImageError
from homeassistant.exceptions import HomeAssistantError

from custom_components.bloomin8_eink_canvas import media_input
from custom_components.bloomin8_eink_canvas.media_player import EinkDisplayMediaPlayer
from http_fixtures import set_body


class MediaInputTests(IsolatedAsyncioTestCase):
    async def test_declared_and_streamed_byte_limits(self):
        response = Mock(content_length=9)
        with self.assertRaises(ValueError):
            await media_input.read_bounded(response, 8)
        response.content.readexactly.assert_not_called()
        response.content_length = None
        response.content.readexactly = AsyncMock(return_value=b"123456789")
        with self.assertRaises(ValueError):
            await media_input.read_bounded(response, 8)
        response.content.readexactly.side_effect = asyncio.IncompleteReadError(b"12345678", 9)
        self.assertEqual(await media_input.read_bounded(response, 8), b"12345678")

    def test_resolution_format_and_file_limits(self):
        data = BytesIO()
        Image.new("RGB", (12, 12)).save(data, "PNG")
        with patch.object(media_input, "MAX_IMAGE_PIXELS", 100), self.assertRaises(ValueError):
            media_input.open_image(data.getvalue())
        with patch.object(Image, "MAX_IMAGE_PIXELS", 4), self.assertRaises(ValueError):
            media_input.open_image(data.getvalue())
        with patch.object(media_input, "MAX_IMAGE_BYTES", 8), self.assertRaises(ValueError):
            media_input.open_image(data.getvalue())
        data = BytesIO()
        Image.new("RGB", (1, 1)).save(data, "TIFF")
        with self.assertRaises(UnidentifiedImageError):
            media_input.open_image(data.getvalue())

    def test_profile_conversion_preserves_transparency(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        for mode, color, options, expected in (
            ("RGBA", (24, 48, 72, 63), {}, (24, 48, 72, 63)),
            ("RGB", (24, 48, 72), {"transparency": (24, 48, 72)}, (24, 48, 72, 0)),
        ):
            with self.subTest(mode=mode):
                data = BytesIO()
                Image.new(mode, (1, 1), color).save(data, "PNG", icc_profile=profile, **options)
                with media_input.open_image(data.getvalue()) as image:
                    self.assertEqual(image.getpixel((0, 0)), expected)

    def test_color_conversion_keeps_the_exif_orientation(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6  # Turn clockwise to view.
        photo = Image.new("RGB", (80, 40), "red")
        photo.paste("blue", (40, 0, 80, 40))
        for image_format in ("JPEG", "PNG", "WEBP"):
            with self.subTest(format=image_format):
                data = BytesIO()
                photo.save(data, image_format, icc_profile=profile, exif=exif)
                with media_input.open_image(data.getvalue()) as image:
                    upright = ImageOps.exif_transpose(image)
                self.assertEqual(upright.size, (40, 80))
                top, bottom = upright.getpixel((20, 10)), upright.getpixel((20, 70))
                self.assertGreater(top[0], top[2])
                self.assertGreater(bottom[2], bottom[0])

    def test_invalid_profile_preserves_pixels(self):
        data = BytesIO()
        Image.new("RGB", (1, 1), (24, 48, 72)).save(data, "PNG", icc_profile=b"invalid")
        with media_input.open_image(data.getvalue()) as image:
            self.assertEqual(image.getpixel((0, 0)), (24, 48, 72))

    async def test_resolved_path_takes_priority_over_url(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "original"
        path.write_bytes(b"photo")
        link = root / "link.jpg"
        link.symlink_to(path)
        hass = Mock(async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        hass.config.is_allowed_path.return_value = False
        item = Mock(path=link, url="/api/image/serve/example/original")
        self.assertEqual(await media_input.read_resolved_image(hass, item), b"photo")
        hass.config.is_allowed_path.assert_not_called()
        with patch.object(media_input, "MAX_IMAGE_BYTES", 2), self.assertRaises(ValueError):
            await media_input.read_resolved_image(hass, item)
        with self.assertRaises(ValueError):
            media_input.read_local_image(hass, link)
        hass.config.is_allowed_path.assert_called_once_with(str(path))

    async def test_resolved_external_url_does_not_require_an_allowlist_entry(self):
        hass = Mock()
        hass.config.is_allowed_external_url.return_value = False
        url = "https://photos.example/photo.jpg"
        with (
            patch.object(media_input, "async_process_play_media_url") as sign,
            patch.object(media_input, "async_get_clientsession") as session,
        ):
            session.return_value.get.return_value.__aenter__.return_value = set_body(Mock(status=200), b"photo")
            self.assertEqual(await media_input.read_resolved_image(hass, Mock(path=None, url=url)), b"photo")
            hass.config.is_allowed_external_url.assert_not_called()
            sign.assert_not_called()
            get = session.return_value.get
            self.assertEqual(str(get.call_args.args[0]), url)
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            with self.assertRaises(ValueError):
                await media_input.download_image(hass, url)
            with self.assertRaises(ValueError):
                await media_input.read_resolved_image(hass, Mock(path=None, url="file:///photo.jpg"))
            get.assert_called_once()

    async def test_disallowed_sources_and_unreadable_images_share_one_error(self):
        hass = Mock(async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        hass.config.is_allowed_external_url.side_effect = lambda url: url.startswith("https://allowed.example/")
        hass.config.is_allowed_path.return_value = False
        player = EinkDisplayMediaPlayer(Mock(), hass, Mock(options={}), "Frame")
        player._screen_height = player._screen_width = 16
        session = MagicMock()
        reply = set_body(Mock(status=200), b"not a photo")
        session.get.return_value.__aenter__.return_value = reply
        with (
            patch.object(media_input, "async_get_clientsession", return_value=session),
            self.assertLogs("custom_components.bloomin8_eink_canvas", "DEBUG") as logs,
        ):
            for source in ["https://blocked.example/image", "file:///photo", "https://user@allowed.example/",
                           "/missing-test-fixture.jpg", "https://allowed.example/image?key=private"]:
                with self.subTest(source=source), self.assertRaises(HomeAssistantError) as raised:
                    await player.async_play_media("image", source)
                self.assertEqual(raised.exception.translation_key, "read_image")
                self.assertFalse(raised.exception.translation_placeholders)
            session.get.assert_called_once()
            self.assertIs(session.get.call_args.kwargs["allow_redirects"], False)
            reply.status = 302
            with self.assertRaises(ValueError):
                await media_input.download_image(hass, "https://allowed.example/image")
        self.assertNotIn("key=private", "\n".join(logs.output))
