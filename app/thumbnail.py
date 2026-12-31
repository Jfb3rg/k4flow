"""One isolated libvips thumbnail job. Input and output are bytes, never filenames."""
import sys

import pyvips

LARGE = 3


def render(data, scan=False):
    pyvips.cache_set_max(0)
    options = dict(access="sequential", fail_on="error")
    if data.startswith(b"\xff\xd8\xff"):
        image = pyvips.Image.jpegload_buffer(data, **options)
        if image.width * image.height > 89_000_000:
            sys.exit(LARGE)
        if scan:
            # Reduce glare and screen patterns before sparse text recognition.
            gray = pyvips.Image.thumbnail_buffer(data, 1400, height=1600, size="down").colourspace("b-w")
            return (gray > 170).invert().pngsave_buffer(keep="none")
        # Downsample in the JPEG decoder before applying EXIF orientation.
        for factor in (8, 4, 2):
            if max(image.width, image.height) >= factor * 240:
                image = pyvips.Image.jpegload_buffer(data, shrink=factor, **options)
                break
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        image = pyvips.Image.pngload_buffer(data, **options)
    else:
        raise ValueError()
    if image.width * image.height > 24_000_000:
        sys.exit(LARGE)
    image = image.thumbnail_image(240, height=240, size="down").colourspace("srgb")
    if image.hasalpha():
        image = image.flatten(background=[255, 255, 255])
    return image.jpegsave_buffer(Q=83, keep="none")


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(render(sys.stdin.buffer.read(), sys.argv[1:] == ["--scan"]))
    except (ValueError, pyvips.Error):
        sys.exit(1)
