# SPDX-License-Identifier: MIT
# Boot logo settings, read by mod/make_logo.py. Put ONE picture or animation in this folder (GIF, JPEG, PNG, ...).
# No picture here: the image keeps ASUS's own logo, untouched.
#
# WARNING: more colours, more frames per second, a bigger box or a longer animation make the GIF bigger. build.py
# stops when the GIF is over MAX_KB, warns whenever these values differ from the defaults, and always stops if the
# GIF does not fit in the BIOS (about 4.4 MB free with no logo). POST lasts only a few seconds, so a long animation
# is cut short anyway; a few seconds of animation at the defaults stay within a few hundred KB.
FPS = 10                 # AMITSE shows each frame at least 100 ms, so more than 10 only adds frames that are never shown
COLORS = 16              # one palette shared by all frames (2 to 255)
BOX = (328, 281)         # the logo is scaled to fit inside this, keeping its aspect ratio; ASUS's 1080p logo is 328x281
DITHER = "bayer"         # ffmpeg paletteuse dither: none, bayer, floyd_steinberg, sierra2, ...
TEXT = ""                # text drawn under the logo; "" draws nothing. Text wider than BOX's width gets cut off
TEXT_SIZE = 28           # in pixels
TEXT_COLOR = "white"
MAX_KB = 800             # size limit for the converted GIF; ASUS's own logo is 117 KB, a 44-frame test animation 341 KB
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
