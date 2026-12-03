import asyncio
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from PIL import Image, UnidentifiedImageError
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

    async def test_resolved_media_uses_home_assistant_allowlists(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "original"
        path.write_bytes(b"photo")
        link = root / "link.jpg"
        link.symlink_to(path)
        hass = Mock(async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        hass.config.is_allowed_path.return_value = False
        item = Mock(path=link, url="/api/image/serve/example/original")
        with self.assertRaises(ValueError):
            await media_input.read_resolved_image(hass, item, "media-source://image_upload/example")
        hass.config.is_allowed_path.assert_called_once_with(str(path))

        hass.config.is_allowed_path.return_value = True
        self.assertEqual(await media_input.read_resolved_image(hass, item, "media-source://image_upload/example"), b"photo")
        with patch.object(media_input, "MAX_IMAGE_BYTES", 2), self.assertRaises(ValueError):
            media_input.read_local_image(hass, path)

        item.path = None
        url = "https://home.example/api/image/serve/example/original?authSig=test"
        hass.config.is_allowed_external_url.return_value = False
        with (
            patch.object(media_input, "async_process_play_media_url", return_value=url),
            patch.object(media_input, "async_get_clientsession") as session,
            self.assertRaises(ValueError),
        ):
            await media_input.read_resolved_image(hass, item, "media-source://image_upload/example")
        hass.config.is_allowed_external_url.assert_called_once_with(url)
        session.assert_not_called()

    async def test_only_immich_photo_view_uses_signed_download(self):
        proxy_path = "/immich/account/asset/fullsize/image/jpeg"
        hass = Mock()
        hass.config.is_allowed_external_url.return_value = False
        with (
            patch.object(media_input, "async_process_play_media_url", side_effect=lambda _, path: f"https://home.example{path}"),
            patch.object(media_input, "async_get_clientsession") as session,
        ):
            for source, url in [
                ("immich", f"https://external.example{proxy_path}"),
                ("immich", "/api/image/serve/example/original"),
                ("other", proxy_path),
            ]:
                with self.subTest(source=source, url=url), self.assertRaises(ValueError):
                    await media_input.read_resolved_image(hass, Mock(path=None, url=url), f"media-source://{source}/asset")
            session.assert_not_called()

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
