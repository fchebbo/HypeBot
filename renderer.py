import cv2
import os
import re
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FFMPEG_TIMEOUT = 180
STROKE_WIDTH   = 6
TEXT_PADDING   = 40   # horizontal margin from canvas edge
BAR_PADDING    = 28   # vertical margin within each bar


_IMPACT = r'C:\Windows\Fonts\impact.ttf'
_EMOJI  = r'C:\Windows\Fonts\seguiemj.ttf'   # Segoe UI Emoji
_ARIAL  = r'C:\Windows\Fonts\arialbd.ttf'

# Matches emoji and symbol characters
_EMOJI_RE = re.compile(
    r'[\U0001F000-\U0001FFFF'  # Misc Symbols, Emoticons, Supplemental Symbols
    r'\U00002600-\U000027BF'   # Misc Symbols, Dingbats
    r'\U00002B00-\U00002BFF'   # Misc Symbols and Arrows
    r'\U0000FE0F'              # VS-16 (emoji presentation selector)
    r'\U0000200D'              # ZWJ
    r']+'
)


def _load_font(size, emoji=False):
    candidates = [_EMOJI, _ARIAL] if emoji else [_IMPACT, _ARIAL]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _split_segments(text):
    """Split text into [(is_emoji, substr), ...] preserving order."""
    result = []
    last = 0
    for m in _EMOJI_RE.finditer(text):
        if m.start() > last:
            result.append((False, text[last:m.start()]))
        result.append((True, m.group()))
        last = m.end()
    if last < len(text):
        result.append((False, text[last:]))
    return [(is_e, t) for is_e, t in result if t]


def _seg_w(draw, text, font, is_emoji):
    sw = 0 if is_emoji else STROKE_WIDTH
    bb = draw.textbbox((0, 0), text, font=font, stroke_width=sw, anchor='lt')
    return bb[2] - bb[0]


def _line_w(draw, segs, fonts):
    return sum(_seg_w(draw, t, fonts[is_e], is_e) for is_e, t in segs)


def _wrap_lines(draw, text, max_w, fonts):
    """Word-wrap text into lines fitting max_w, emoji-aware."""
    words = text.split()
    lines = []
    current = []

    for word in words:
        trial = current + [word]
        segs  = _split_segments(' '.join(trial))
        if _line_w(draw, segs, fonts) <= max_w or not current:
            current = trial
        else:
            lines.append(' '.join(current))
            current = [word]

    if current:
        lines.append(' '.join(current))

    return lines or [text]


def _bar_regions(clip_w, clip_h, fg_zoom=1.0):
    """Return (top_bar_bottom, bottom_bar_top) for a 9:16 clip from a 16:9 source."""
    fg_h = int(clip_w * 9 / 16)
    if fg_h % 2 != 0:
        fg_h -= 1
    fg_h = int(fg_h * fg_zoom)
    if fg_h % 2 != 0:
        fg_h -= 1
    fg_y = (clip_h - fg_h) // 2
    return fg_y, fg_y + fg_h


def _draw_emoji_outlined(draw, x, y, text, font, stroke=STROKE_WIDTH):
    """Render a color emoji with a black outline via alpha-channel dilation.

    PIL's stroke_width doesn't work on color/bitmap emoji fonts, so we render
    the emoji onto an isolated layer, dilate its alpha channel to form an outline
    mask, fill that mask black, then composite outline + emoji onto the canvas.
    """
    img = draw._image
    bb  = draw.textbbox((x, y), text, font=font, anchor='lt')

    pad = stroke + 2
    w   = bb[2] - bb[0] + pad * 2
    h   = bb[3] - bb[1] + pad * 2
    if w <= 0 or h <= 0:
        draw.text((x, y), text, font=font, fill=(255, 255, 255, 255), anchor='lt')
        return

    layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    ld    = ImageDraw.Draw(layer)
    ld.text((pad + x - bb[0], pad + y - bb[1]), text, font=font,
            fill=(255, 255, 255, 255), anchor='lt')

    _, _, _, alpha    = layer.split()
    outline_alpha     = alpha.filter(ImageFilter.MaxFilter(stroke * 2 + 1))
    black             = Image.new('RGBA', (w, h), (0, 0, 0, 255))
    black.putalpha(outline_alpha)

    ox, oy = bb[0] - pad, bb[1] - pad
    img.paste(black, (ox, oy), black)
    img.paste(layer, (ox, oy), layer)


def _draw_bar_text(draw, text, clip_w, bar_top, bar_bottom, max_size=120, min_size=24):
    if not text or bar_bottom <= bar_top:
        return

    max_w = clip_w - TEXT_PADDING * 2
    max_h = (bar_bottom - bar_top) - BAR_PADDING * 2
    size  = max_size

    while size >= min_size:
        impact_font = _load_font(size, emoji=False)
        emoji_font  = _load_font(size, emoji=True)
        fonts = {False: impact_font, True: emoji_font}

        lines = _wrap_lines(draw, text, max_w, fonts)

        # Line height from Impact (dominant font)
        lh_bb   = draw.textbbox((0, 0), 'Ag', font=impact_font,
                                stroke_width=STROKE_WIDTH, anchor='lt')
        line_h  = lh_bb[3] - lh_bb[1]
        line_gap = max(4, int(line_h * 0.12))
        total_h  = len(lines) * line_h + (len(lines) - 1) * line_gap

        fits_w = all(
            _line_w(draw, _split_segments(l), fonts) <= max_w
            for l in lines
        )

        if fits_w and total_h <= max_h:
            break

        size -= 4

    # Centre the text block in the bar
    bar_cy = bar_top + (bar_bottom - bar_top) // 2
    y = bar_cy - total_h // 2

    for line in lines:
        segs   = _split_segments(line)
        total_lw = _line_w(draw, segs, fonts)
        x = (clip_w - total_lw) // 2

        for is_emoji, seg_text in segs:
            font = fonts[is_emoji]
            if is_emoji:
                _draw_emoji_outlined(draw, x, y, seg_text, font)
            else:
                draw.text(
                    (x, y), seg_text,
                    font=font,
                    fill=(255, 255, 255, 255),
                    stroke_width=STROKE_WIDTH,
                    stroke_fill=(0, 0, 0, 255),
                    anchor='lt',
                )
            x += _seg_w(draw, seg_text, font, is_emoji)

        y += line_h + line_gap


def render_with_text(clip_path, above_text, below_text, output_path, log_fn=print, hook=False, hook_offset=2.8, normalize_audio=False, hook_transition='none', cut_end_sec=0.0, hook_only=False, fg_zoom=1.0, hook_above=None, hook_below=None, logo_path=None):
    cap        = cv2.VideoCapture(clip_path)
    clip_w     = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    clip_h     = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    fps         = cap.get(cv2.CAP_PROP_FPS)
    total_dur  = frame_count / fps if fps else 0.0
    cap.release()

    log_fn(f"📏  Source: {clip_w}x{clip_h}  frames={frame_count:.0f}  fps={fps:.2f}  dur={total_dur:.3f}s")

    if not clip_w or not clip_h:
        log_fn("❌  Could not read clip dimensions.")
        return False

    log_fn(f"🎨  Compositing text onto {clip_w}x{clip_h} canvas...")

    top_bar_bottom, bottom_bar_top = _bar_regions(clip_w, clip_h, fg_zoom)

    def _paste_logo(canvas):
        if not (logo_path and os.path.exists(logo_path)):
            return
        bar_h = clip_h - bottom_bar_top
        if bar_h < 20:
            return
        try:
            logo = Image.open(logo_path).convert('RGBA')
            logo_h = min(int(bar_h * 0.4), int(clip_w * 0.16))
            scale  = logo_h / logo.height
            logo_w = int(logo.width * scale)
            logo   = logo.resize((logo_w, logo_h), Image.LANCZOS)
            margin = int(clip_w * 0.04)
            logo_x = clip_w - logo_w - margin
            logo_y = clip_h - logo_h - margin
            canvas.paste(logo, (logo_x, logo_y), logo)
        except Exception as e:
            log_fn(f"⚠️  Watermark logo failed: {e}")

    overlay = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 0))
    draw    = ImageDraw.Draw(overlay)

    if above_text:
        _draw_bar_text(draw, above_text.upper(), clip_w, 0, top_bar_bottom)
    if below_text:
        _draw_bar_text(draw, below_text.upper(), clip_w, bottom_bar_top, clip_h)
    _paste_logo(overlay)

    tmp      = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
    tmp_path = tmp.name
    tmp.close()
    overlay.save(tmp_path)

    # Optional separate text overlay for the hook section
    has_split_text = hook and (hook_above is not None or hook_below is not None)
    hook_png_path  = None
    if has_split_text:
        _ha = hook_above if hook_above is not None else above_text
        _hb = hook_below if hook_below is not None else below_text
        hook_ov   = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 0))
        hook_draw = ImageDraw.Draw(hook_ov)
        if _ha:
            _draw_bar_text(hook_draw, _ha.upper(), clip_w, 0, top_bar_bottom)
        if _hb:
            _draw_bar_text(hook_draw, _hb.upper(), clip_w, bottom_bar_top, clip_h)
        _paste_logo(hook_ov)
        htmp          = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        hook_png_path = htmp.name
        htmp.close()
        hook_ov.save(hook_png_path)

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    log_fn("🎬  Encoding final clip...")
    extra_tmp_files = []
    if hook_png_path:
        extra_tmp_files.append(hook_png_path)

    if normalize_audio:
        log_fn("🔊  Audio normalization: on (compressor + hard limiter)")

    if hook and hook_only:
        effective_end = round(max(0.1, total_dur - cut_end_sec), 3) if cut_end_sec > 0 else None
        clip_end      = effective_end if effective_end else total_dur
        hook_start    = round(max(0.0, clip_end - hook_offset), 3)
        cut_note      = f" (cut last {cut_end_sec}s)" if effective_end else ""
        log_fn(f"🪝  Hook only: last {hook_offset}s (from {hook_start:.2f}s){cut_note}")

        hv_end  = f":end={effective_end}" if effective_end else ""
        hv_trim = f"[0:v]trim=start={hook_start}{hv_end},setpts=PTS-STARTPTS[hv]"
        ha_trim = f"[0:a]atrim=start={hook_start}{hv_end},asetpts=PTS-STARTPTS[ha]"

        if hook_transition and hook_transition != 'none':
            T            = 0.5
            xfade_offset = round(max(0.0, hook_offset - T), 3)
            xfade_type   = _XFADE_MAP.get(hook_transition, hook_transition)
            log_fn(f"✨  Transition to black: {hook_transition} ({T}s)")
            audio_map  = '[ca]'
            audio_fade = (
                f"[ha]afade=t=out:st={xfade_offset}:d={T},"
                f"acompressor=threshold=0.063:ratio=15:attack=100:release=800,alimiter=limit=0.65:level=disabled[ca]"
                if normalize_audio else
                f"[ha]afade=t=out:st={xfade_offset}:d={T}[ca]"
            )
            # xfade requires both inputs to share pixel format and frame rate;
            # normalize [hv] to yuv420p@30fps and force the same on the color source.
            hv_trim_xf = f"[0:v]trim=start={hook_start}{hv_end},setpts=PTS-STARTPTS,format=yuv420p,fps=30[hv]"
            filter_complex = (
                f"{hv_trim_xf};{ha_trim};"
                f"color=c=black:s={clip_w}x{clip_h}:r=30:d={T},format=yuv420p[black];"
                f"[hv][black]xfade=transition={xfade_type}:duration={T}:offset={xfade_offset}[cv];"
                f"[cv][1:v]overlay=0:0[outv];"
                f"{audio_fade}"
            )
        else:
            if normalize_audio:
                audio_map    = '[ca]'
                audio_filter = ";[ha]acompressor=threshold=0.063:ratio=15:attack=100:release=800,alimiter=limit=0.65:level=disabled[ca]"
            else:
                audio_map    = '[ha]'
                audio_filter = ""
            filter_complex = (
                f"{hv_trim};{ha_trim};"
                f"[hv][1:v]overlay=0:0[outv]"
                f"{audio_filter}"
            )

        cmd = [
            'ffmpeg', '-y',
            '-i', clip_path,
            '-i', tmp_path,
            '-filter_complex', filter_complex,
            '-map', '[outv]',
            '-map', audio_map,
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ]

    elif hook:
        effective_end = round(max(0.1, total_dur - cut_end_sec), 3) if cut_end_sec > 0 else None
        clip_end      = effective_end if effective_end else total_dur
        hook_start    = round(max(0.0, clip_end - hook_offset), 3)
        cut_note      = f" (cut last {cut_end_sec}s)" if effective_end else ""
        log_fn(f"🪝  Hook: prepending last {hook_offset}s (from {hook_start:.2f}s){cut_note}")

        hv_end = f":end={effective_end}" if effective_end else ""

        if hook_transition and hook_transition != 'none':
            T            = 0.5
            xfade_offset = round(max(0.0, hook_offset - T), 3)
            xfade_type   = _XFADE_MAP.get(hook_transition, hook_transition)
            log_fn(f"✨  Transition: {hook_transition} ({T}s)  hook_start={hook_start:.3f}s  xfade_offset={xfade_offset:.3f}s  fv_dur={clip_end:.3f}s  expected_out={(hook_offset + clip_end - T):.3f}s")

            # Pre-extract the hook segment to a temp file so xfade has two truly independent
            # inputs. A single-source split+xfade stalls the filter scheduler when the hook
            # trim must discard 8+ seconds of frames before it yields output, causing the
            # full-clip branch to receive a truncated stream (reproducible with zoom clips
            # that have sparse keyframes).
            tmp_hook_file = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False)
            tmp_hook      = tmp_hook_file.name
            tmp_hook_file.close()
            extra_tmp_files.append(tmp_hook)

            if has_split_text:
                # Bake hook text into the extracted segment so it fades out with the hook
                hook_fc = (
                    f"[0:v]trim=start={hook_start}{hv_end},setpts=PTS-STARTPTS[hv];"
                    f"[hv][1:v]overlay=0:0[hv_text];"
                    f"[0:a]atrim=start={hook_start}{hv_end},asetpts=PTS-STARTPTS[ha]"
                )
                hook_extract_inputs = ['-i', clip_path, '-i', hook_png_path]
                hook_vmap = '[hv_text]'
            else:
                hook_fc = (
                    f"[0:v]trim=start={hook_start}{hv_end},setpts=PTS-STARTPTS[hv];"
                    f"[0:a]atrim=start={hook_start}{hv_end},asetpts=PTS-STARTPTS[ha]"
                )
                hook_extract_inputs = ['-i', clip_path]
                hook_vmap = '[hv]'
            hook_extract = subprocess.run(
                [
                    'ffmpeg', '-y',
                    *hook_extract_inputs,
                    '-filter_complex', hook_fc,
                    '-map', hook_vmap, '-map', '[ha]',
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
                    tmp_hook,
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT,
            )
            if hook_extract.returncode != 0:
                log_fn("❌  Hook extraction failed: " + hook_extract.stderr.decode(errors='replace')[-400:])
                return False

            _hc = cv2.VideoCapture(tmp_hook)
            _hf, _hfps = _hc.get(cv2.CAP_PROP_FRAME_COUNT), _hc.get(cv2.CAP_PROP_FPS)
            _hc.release()
            log_fn(f"🔍  tmp_hook: {_hf:.0f} frames @ {_hfps:.2f}fps = {_hf/_hfps if _hfps else 0:.3f}s")

            # Direct xfade between independent files — no trim filter needed.
            # Using -to on the clip_path input (if effective_end is set) to limit read
            # duration without any filter-side truncation.
            fv_input = ['-to', str(effective_end), '-i', clip_path] if effective_end else ['-i', clip_path]
            audio_tail = (
                f"[0:a][1:a]acrossfade=d={T}[ca_pre];"
                f"[ca_pre]acompressor=threshold=0.063:ratio=15:attack=100:release=800,alimiter=limit=0.65:level=disabled[ca]"
                if normalize_audio else
                f"[0:a][1:a]acrossfade=d={T}[ca]"
            )
            # With split text the hook text is already baked into tmp_hook; apply main
            # text only once the hook ends so it doesn't bleed over the hook section.
            text_enable = f":enable='gte(t,{hook_offset})'" if has_split_text else ""
            filter_complex = (
                f"[0:v][1:v]xfade=transition={xfade_type}:duration={T}:offset={xfade_offset}[cv];"
                f"{audio_tail};"
                f"[cv][2:v]overlay=0:0{text_enable}[outv]"
            )
            log_fn(f"🔍  filter_complex: {filter_complex}")
            cmd = [
                'ffmpeg', '-y',
                '-i', tmp_hook,   # [0] hook segment (pre-extracted)
                *fv_input,        # [1] full clip (optionally time-limited)
                '-i', tmp_path,   # [2] main text PNG
                '-filter_complex', filter_complex,
                '-map', '[outv]',
                '-map', '[ca]',
                '-c:v', 'libx264', '-crf', '18',
                '-profile:v', 'high', '-level:v', '4.2',
                '-g', '30', '-keyint_min', '30',
                '-preset', 'slow', '-pix_fmt', 'yuv420p',
                '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
                '-movflags', '+faststart',
                output_path,
            ]
        else:
            split_v = "[0:v]split=2[hv_src][fv_src]"
            split_a = "[0:a]asplit=2[ha_src][fa_src]"
            hv_trim = f"[hv_src]trim=start={hook_start}{hv_end},setpts=PTS-STARTPTS[hv]"
            ha_trim = f"[ha_src]atrim=start={hook_start}{hv_end},asetpts=PTS-STARTPTS[ha]"
            fv_trim = (f"[fv_src]trim=end={effective_end},setpts=PTS-STARTPTS[fv]" if effective_end
                       else "[fv_src]setpts=PTS-STARTPTS[fv]")
            fa_trim = (f"[fa_src]atrim=end={effective_end},asetpts=PTS-STARTPTS[fa]" if effective_end
                       else "[fa_src]asetpts=PTS-STARTPTS[fa]")
            audio_tail = "[ha][fa]concat=n=2:v=0:a=1[ca_pre];[ca_pre]acompressor=threshold=0.063:ratio=15:attack=100:release=800,alimiter=limit=0.65:level=disabled[ca]" if normalize_audio \
                    else "[ha][fa]concat=n=2:v=0:a=1[ca]"
            if has_split_text:
                # hook text ([1:v]) on hook portion, main text ([2:v]) on main portion
                filter_complex = (
                    f"{split_v};{split_a};"
                    f"{hv_trim};{ha_trim};{fv_trim};{fa_trim};"
                    f"[hv][fv]concat=n=2:v=1:a=0[cv_raw];"
                    f"{audio_tail};"
                    f"[cv_raw][1:v]overlay=0:0:enable='lt(t,{hook_offset})'[with_hook_text];"
                    f"[with_hook_text][2:v]overlay=0:0:enable='gte(t,{hook_offset})'[outv]"
                )
                cmd = [
                    'ffmpeg', '-y',
                    '-i', clip_path,
                    '-i', hook_png_path,  # [1:v] hook text
                    '-i', tmp_path,       # [2:v] main text
                    '-filter_complex', filter_complex,
                    '-map', '[outv]',
                    '-map', '[ca]',
                    '-c:v', 'libx264', '-crf', '18',
                    '-profile:v', 'high', '-level:v', '4.2',
                    '-g', '30', '-keyint_min', '30',
                    '-preset', 'slow', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
                    '-movflags', '+faststart',
                    output_path,
                ]
            else:
                filter_complex = (
                    f"{split_v};{split_a};"
                    f"{hv_trim};{ha_trim};{fv_trim};{fa_trim};"
                    f"[hv][fv]concat=n=2:v=1:a=0[cv];"
                    f"{audio_tail};"
                    f"[cv][1:v]overlay=0:0[outv]"
                )
                cmd = [
                    'ffmpeg', '-y',
                    '-i', clip_path,
                    '-i', tmp_path,
                    '-filter_complex', filter_complex,
                    '-map', '[outv]',
                    '-map', '[ca]',
                    '-c:v', 'libx264', '-crf', '18',
                    '-profile:v', 'high', '-level:v', '4.2',
                    '-g', '30', '-keyint_min', '30',
                    '-preset', 'slow', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
                    '-movflags', '+faststart',
                    output_path,
                ]
    else:
        af_args = ['-af', 'acompressor=threshold=0.063:ratio=15:attack=100:release=800,alimiter=limit=0.65:level=disabled'] if normalize_audio else []
        t_args  = ['-t', str(round(max(0.1, total_dur - cut_end_sec), 3))] if cut_end_sec > 0 else []
        cmd = [
            'ffmpeg', '-y',
            '-i', clip_path,
            '-i', tmp_path,
            '-filter_complex', '[0:v][1:v]overlay=0:0',
            '-c:v', 'libx264', '-b:v', '15M', '-maxrate', '20M', '-bufsize', '30M',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            *af_args,
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            *t_args,
            output_path,
        ]

    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
        if result.returncode != 0:
            log_fn("❌  FFmpeg error: " + result.stderr.decode(errors='replace')[-400:])
            return False
        _oc = cv2.VideoCapture(output_path)
        _of, _ofps = _oc.get(cv2.CAP_PROP_FRAME_COUNT), _oc.get(cv2.CAP_PROP_FPS)
        _oc.release()
        log_fn(f"🔍  Output: {_of:.0f} frames @ {_ofps:.2f}fps = {_of/_ofps if _ofps else 0:.3f}s")
        log_fn("✅  Final clip ready.")
        return True
    except subprocess.TimeoutExpired:
        log_fn("⚠️  FFmpeg timed out.")
        return False
    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in [tmp_path] + extra_tmp_files:
            try:
                os.unlink(f)
            except Exception:
                pass


def render_replay(
    clip_path,
    top_text,
    replay_text,
    c4_time,
    slowmo_input,
    slowmo_factor,
    zoom_factor,
    crossfade_dur,
    output_path,
    log_fn=print,
    ko_hook=False,
    ko_hook_offset=6.0,
):
    cap       = cv2.VideoCapture(clip_path)
    clip_w    = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    clip_h    = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total_dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / cap.get(cv2.CAP_PROP_FPS)
    cap.release()

    if not clip_w or not clip_h:
        log_fn("❌  Could not read clip dimensions.")
        return False

    tmp = []

    def _tmp_mp4():
        t = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False)
        t.close()
        tmp.append(t.name)
        return t.name

    def _run(cmd, label):
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
        if r.returncode != 0:
            log_fn(f"❌  {label}: " + r.stderr.decode(errors='replace')[-400:])
            return False
        return True

    # Pre-trim to KO hook if requested
    if ko_hook:
        hook_start = round(max(0.0, total_dur - ko_hook_offset), 3)
        log_fn(f"✂️  Trimming to last {ko_hook_offset}s (from {hook_start:.2f}s)...")
        trimmed = _tmp_mp4()
        if not _run([
            'ffmpeg', '-y', '-i', clip_path,
            '-filter_complex',
            f"[0:v]trim=start={hook_start},setpts=PTS-STARTPTS[v];"
            f"[0:a]atrim=start={hook_start},asetpts=PTS-STARTPTS[a]",
            '-map', '[v]', '-map', '[a]',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
            trimmed,
        ], "KO hook trim"):
            for f in tmp:
                try: os.unlink(f)
                except: pass
            return False
        clip_path = trimmed
        cap2 = cv2.VideoCapture(clip_path)
        total_dur = cap2.get(cv2.CAP_PROP_FRAME_COUNT) / cap2.get(cv2.CAP_PROP_FPS)
        cap2.release()

    c4_time     = round(min(c4_time, total_dur - 0.1), 3)
    end_b       = round(min(c4_time + slowmo_input, total_dur), 3)
    slowmo_pts  = round(1.0 / slowmo_factor, 4)
    crop_w      = int(clip_w / zoom_factor) & ~1
    crop_h      = int(clip_h / zoom_factor) & ~1
    crop_x      = (clip_w - crop_w) // 2
    crop_y      = (clip_h - crop_h) // 2

    top_bar_bottom, _ = _bar_regions(clip_w, clip_h)

    try:
        # --- Part 1: full clip + top text overlay ---
        log_fn(f"🎨  Creating text overlay...")
        ov = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(ov)
        if top_text:
            _draw_bar_text(draw, top_text.upper(), clip_w, 0, top_bar_bottom)
        ov_png = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        ov_png.close()
        ov.save(ov_png.name)
        tmp.append(ov_png.name)

        part1 = _tmp_mp4()
        log_fn("🎬  Rendering Part 1 (full clip + text)...")
        if not _run([
            'ffmpeg', '-y',
            '-i', clip_path, '-i', ov_png.name,
            '-filter_complex', '[0:v][1:v]overlay=0:0',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
            part1,
        ], "Part 1"): return False

        # --- Replay Segment A: 0 → c4_time (normal) ---
        segA = _tmp_mp4()
        log_fn(f"🎬  Replay A: 0s → {c4_time}s (normal speed)...")
        if c4_time > 0.05:
            if not _run([
                'ffmpeg', '-y', '-i', clip_path,
                '-filter_complex',
                f"[0:v]trim=start=0:end={c4_time},setpts=PTS-STARTPTS[v];"
                f"[0:a]atrim=start=0:end={c4_time},asetpts=PTS-STARTPTS[a]",
                '-map', '[v]', '-map', '[a]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
                segA,
            ], "Seg A"): return False
        else:
            segA = None  # skip if c4_time is essentially 0

        # --- Replay Segment B: c4_time → end_b (slowmo + zoom) ---
        segB = _tmp_mp4()
        log_fn(f"🎬  Replay B: {c4_time}s → {end_b}s ({slowmo_factor}x speed, {zoom_factor}x zoom)...")
        if not _run([
            'ffmpeg', '-y', '-i', clip_path,
            '-filter_complex',
            f"[0:v]trim=start={c4_time}:end={end_b},setpts={slowmo_pts}*(PTS-STARTPTS),"
            f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y},scale={clip_w}:{clip_h}[v];"
            f"[0:a]atrim=start={c4_time}:end={end_b},asetpts=PTS-STARTPTS,atempo={slowmo_factor}[a]",
            '-map', '[v]', '-map', '[a]',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
            segB,
        ], "Seg B"): return False

        # --- Replay Segment C: end_b → end (normal) ---
        segC = None
        if end_b < total_dur - 0.1:
            segC = _tmp_mp4()
            log_fn(f"🎬  Replay C: {end_b}s → end (normal speed)...")
            if not _run([
                'ffmpeg', '-y', '-i', clip_path,
                '-filter_complex',
                f"[0:v]trim=start={end_b},setpts=PTS-STARTPTS[v];"
                f"[0:a]atrim=start={end_b},asetpts=PTS-STARTPTS[a]",
                '-map', '[v]', '-map', '[a]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
                segC,
            ], "Seg C"): return False

        # --- Concat replay segments ---
        replay = _tmp_mp4()
        concat_f = tempfile.NamedTemporaryFile(suffix='.txt', delete=False, mode='w')
        segs = [s for s in [segA, segB, segC] if s]
        for s in segs:
            concat_f.write(f"file '{s}'\n")
        concat_path = concat_f.name
        concat_f.close()
        tmp.append(concat_path)

        log_fn("🔗  Joining replay segments...")
        if not _run([
            'ffmpeg', '-y',
            '-f', 'concat', '-safe', '0', '-i', concat_path,
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
            replay,
        ], "Replay concat"): return False

        # Apply replay text overlay if provided
        if replay_text:
            ov2 = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 0))
            draw2 = ImageDraw.Draw(ov2)
            _draw_bar_text(draw2, replay_text.upper(), clip_w, 0, top_bar_bottom)
            ov2_png = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
            ov2_png.close()
            ov2.save(ov2_png.name)
            tmp.append(ov2_png.name)
            replay_with_text = _tmp_mp4()
            if not _run([
                'ffmpeg', '-y',
                '-i', replay, '-i', ov2_png.name,
                '-filter_complex', '[0:v][1:v]overlay=0:0',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
                replay_with_text,
            ], "Replay text"): return False
            replay = replay_with_text

        # --- Crossfade Part1 + Replay ---
        log_fn("✨  Applying crossfade transition...")
        cap1  = cv2.VideoCapture(part1)
        dur1  = cap1.get(cv2.CAP_PROP_FRAME_COUNT) / cap1.get(cv2.CAP_PROP_FPS)
        cap1.release()
        offset = round(max(0.0, dur1 - crossfade_dur), 3)

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        if not _run([
            'ffmpeg', '-y',
            '-i', part1, '-i', replay,
            '-filter_complex',
            f"[0:v][1:v]xfade=transition=fade:duration={crossfade_dur}:offset={offset}[v];"
            f"[0:a][1:a]acrossfade=d={crossfade_dur}[a]",
            '-map', '[v]', '-map', '[a]',
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ], "Crossfade"): return False

        log_fn("✅  Replay clip ready!")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp:
            try:
                os.unlink(f)
            except Exception:
                pass


def render_stitch(
    clip1_path, clip2_path,
    above1, below1, hook_offset1,
    above2, below2, hook_offset2,
    transition_text,
    output_path,
    log_fn=print,
):
    def _read_clip_info(path):
        cap = cv2.VideoCapture(path)
        w   = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h   = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / cap.get(cv2.CAP_PROP_FPS)
        cap.release()
        return w, h, dur

    clip_w, clip_h, dur1 = _read_clip_info(clip1_path)
    _,      _,      dur2 = _read_clip_info(clip2_path)

    if not clip_w or not clip_h:
        log_fn("❌  Could not read clip dimensions.")
        return False

    top_bar_bottom, bottom_bar_top = _bar_regions(clip_w, clip_h)

    def _make_overlay(above, below):
        img  = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        if above:
            _draw_bar_text(draw, above.upper(), clip_w, 0, top_bar_bottom)
        if below:
            _draw_bar_text(draw, below.upper(), clip_w, bottom_bar_top, clip_h)
        t = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        t.close()
        img.save(t.name)
        return t.name

    def _make_title_card(text):
        img  = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 255))
        draw = ImageDraw.Draw(img)
        _draw_bar_text(draw, text.upper(), clip_w, 0, clip_h, max_size=100)
        t = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        t.close()
        img.save(t.name)
        return t.name

    tmp_pngs = []
    tmp_vids = []

    try:
        log_fn(f"🎨  Compositing overlays  ({clip_w}x{clip_h})...")
        ov1  = _make_overlay(above1, below1);  tmp_pngs.append(ov1)
        ov2  = _make_overlay(above2, below2);  tmp_pngs.append(ov2)
        card = _make_title_card(transition_text); tmp_pngs.append(card)

        def _render_hook(clip_path, overlay_path, offset, label):
            clip_dur = dur1 if label == '1' else dur2
            start    = round(max(0.0, clip_dur - offset), 3)
            t = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False)
            t.close()
            log_fn(f"🎬  Rendering clip {label} hook ({offset}s from end)...")
            # Use atrim/vtrim so audio and video trim in perfect sync — avoids
            # the brief audio dropout that fast-seek (-ss before -i) causes at boundaries
            fc = (
                f"[0:v]trim=start={start},setpts=PTS-STARTPTS[tv];"
                f"[0:a]atrim=start={start},asetpts=PTS-STARTPTS[ta];"
                f"[tv][1:v]overlay=0:0[v]"
            )
            cmd = [
                'ffmpeg', '-y',
                '-i', clip_path,
                '-i', overlay_path,
                '-filter_complex', fc,
                '-map', '[v]', '-map', '[ta]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k',
                '-preset', 'ultrafast', '-r', '30',
                t.name,
            ]
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
            if r.returncode != 0:
                log_fn(f"❌  Clip {label} failed: " + r.stderr.decode(errors='replace')[-400:])
                return None
            return t.name

        h1 = _render_hook(clip1_path, ov1, hook_offset1, '1')
        if not h1: return False
        tmp_vids.append(h1)

        # Title card video (1 second, silent audio)
        log_fn("🎬  Rendering transition card...")
        tc = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False)
        tc.close()
        cmd_card = [
            'ffmpeg', '-y',
            '-loop', '1', '-i', card,
            '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
            '-t', '1', '-r', '30',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k',
            '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-shortest',
            tc.name,
        ]
        r = subprocess.run(cmd_card, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
        if r.returncode != 0:
            log_fn("❌  Title card failed: " + r.stderr.decode(errors='replace')[-400:])
            return False
        tmp_vids.append(tc.name)

        h2 = _render_hook(clip2_path, ov2, hook_offset2, '2')
        if not h2: return False
        tmp_vids.append(h2)

        # Concat all three
        log_fn("🔗  Stitching clips together...")
        concat_f = tempfile.NamedTemporaryFile(suffix='.txt', delete=False, mode='w')
        for v in tmp_vids:
            concat_f.write(f"file '{v}'\n")
        concat_path = concat_f.name
        concat_f.close()
        tmp_pngs.append(concat_path)

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        cmd_cat = [
            'ffmpeg', '-y',
            '-f', 'concat', '-safe', '0', '-i', concat_path,
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ]
        r = subprocess.run(cmd_cat, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
        if r.returncode != 0:
            log_fn("❌  Concat failed: " + r.stderr.decode(errors='replace')[-400:])
            return False

        log_fn("✅  Stitch complete!")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp_pngs + tmp_vids:
            try:
                os.unlink(f)
            except Exception:
                pass


# ── Montage ──────────────────────────────────────────────────────────────────

_XFADE_MAP = {'fade': 'fade', 'crossfade': 'dissolve', 'flash': 'fadewhite'}


def _concat_segments(segments, output_path, log_fn):
    """Concatenate pre-extracted segment files.
    Each segment has {path, duration, transition} where transition (ignored for
    segment 0) is the xfade type from the previous segment, or 'cut'."""
    n = len(segments)
    transitions = [s.get('transition', 'cut') for s in segments[1:]]
    T = 0.3

    if all(t == 'cut' for t in transitions):
        inputs = []
        for seg in segments:
            inputs += ['-i', seg['path']]
        filter_str = (
            ''.join(f'[{i}:v][{i}:a]' for i in range(n)) +
            f'concat=n={n}:v=1:a=1[outv][outa]'
        )
        cmd = ['ffmpeg', '-y'] + inputs + [
            '-filter_complex', filter_str,
            '-map', '[outv]', '-map', '[outa]',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
            output_path,
        ]
        try:
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
            if r.returncode != 0:
                log_fn("❌  FFmpeg concat error: " + r.stderr.decode(errors='replace')[-400:])
                return False
            return True
        except subprocess.TimeoutExpired:
            log_fn("⚠️  FFmpeg concat timed out.")
            return False

    # Sequential pair-by-pair merging — handles mixed and uniform xfade transitions
    tmp_outs = []
    txt_files = []

    def _tmp():
        p = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False).name
        tmp_outs.append(p)
        return p

    try:
        current_path = segments[0]['path']
        current_dur  = segments[0]['duration']

        for k in range(1, n):
            seg      = segments[k]
            tr       = seg.get('transition', 'cut')
            out_path = output_path if k == n - 1 else _tmp()

            if tr == 'cut':
                concat_f = tempfile.NamedTemporaryFile(suffix='.txt', delete=False, mode='w', encoding='utf-8')
                concat_f.write(f"file '{current_path}'\n")
                concat_f.write(f"file '{seg['path']}'\n")
                txt_files.append(concat_f.name)
                concat_f.close()
                cmd = [
                    'ffmpeg', '-y',
                    '-f', 'concat', '-safe', '0', '-i', concat_f.name,
                    '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
                    out_path,
                ]
                current_dur = current_dur + seg['duration']
            else:
                xfade_type = _XFADE_MAP.get(tr, tr)
                offset = round(max(0.0, current_dur - T), 3)
                cmd = [
                    'ffmpeg', '-y',
                    '-i', current_path, '-i', seg['path'],
                    '-filter_complex',
                    f"[0:v][1:v]xfade=transition={xfade_type}:duration={T}:offset={offset}[v];"
                    f"[0:a][1:a]acrossfade=d={T}[a]",
                    '-map', '[v]', '-map', '[a]',
                    '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
                    out_path,
                ]
                current_dur = current_dur + seg['duration'] - T

            try:
                r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
                if r.returncode != 0:
                    log_fn(f"❌  FFmpeg merge [{k}] error: " + r.stderr.decode(errors='replace')[-400:])
                    return False
            except subprocess.TimeoutExpired:
                log_fn(f"⚠️  FFmpeg merge [{k}] timed out.")
                return False

            current_path = out_path

        return True
    finally:
        for f in tmp_outs + txt_files:
            try:
                os.unlink(f)
            except Exception:
                pass


def _apply_per_clip_texts(video_path, segments, output_path, fg_zoom, log_fn, tmp_files):
    """Overlay per-segment text using time-based FFmpeg enable conditions."""
    cap = cv2.VideoCapture(video_path)
    vid_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    vid_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    top_bar_bottom, _ = _bar_regions(vid_w, vid_h, fg_zoom)

    # Collect text segments with their timestamps
    text_segs = []
    t = 0.0
    for seg in segments:
        t_end = t + seg['duration']
        txt = (seg.get('seg_text') or '').strip()
        if txt:
            text_segs.append((t, t_end, txt))
        t = t_end

    if not text_segs:
        return True  # nothing to do

    ffmpeg_inputs = [video_path]
    filter_parts  = []
    prev_tag      = '[0:v]'

    for i, (t_start, t_end, txt) in enumerate(text_segs):
        ov = Image.new('RGBA', (vid_w, vid_h), (0, 0, 0, 0))
        _draw_bar_text(ImageDraw.Draw(ov), txt.upper(), vid_w, 0, top_bar_bottom)
        png = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        ov.save(png.name); png.close()
        tmp_files.append(png.name)
        ffmpeg_inputs.append(png.name)

        inp_idx = len(ffmpeg_inputs) - 1
        out_tag = '[outv]' if i == len(text_segs) - 1 else f'[vtxt{i}]'
        filter_parts.append(
            f"{prev_tag}[{inp_idx}:v]overlay=0:0:enable='between(t,{t_start:.3f},{t_end:.3f})'{out_tag}"
        )
        prev_tag = out_tag

    inputs_flat = []
    for p in ffmpeg_inputs:
        inputs_flat += ['-i', p]

    cmd = [
        'ffmpeg', '-y', *inputs_flat,
        '-filter_complex', ';'.join(filter_parts),
        '-map', '[outv]', '-map', '0:a',
        '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
        output_path,
    ]
    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
    if r.returncode != 0:
        log_fn("❌  Per-clip text overlay failed: " + r.stderr.decode(errors='replace')[-400:])
        return False
    return True


def render_montage(clips_info, top_text, transition, output_path, log_fn=print, logo_path=None, black_top_bar=False, fg_zoom=1.0):
    """
    clips_info:    list of {path, hook_offset, end_early, top_text (optional per-clip override)}
    transition:    'cut' | 'fade' | 'crossfade' | 'flash'
    logo_path:     optional image to fill the bottom bar
    black_top_bar: if True, paint the top bar solid black
    """
    tmp_files = []
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    def _tmp():
        p = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False).name
        tmp_files.append(p)
        return p

    try:
        segments = []
        for i, info in enumerate(clips_info):
            cap = cv2.VideoCapture(info['path'])
            fps       = cap.get(cv2.CAP_PROP_FPS) or 30
            total_dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
            src_w     = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            src_h     = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            cap.release()

            hook_offset = float(info.get('hook_offset', 5.0))
            end_early   = float(info.get('end_early', 0.0))
            seg_start   = round(max(0.0, total_dur - hook_offset), 3)
            seg_dur     = round(hook_offset - end_early, 3)

            if seg_dur <= 0:
                log_fn(f"⚠️  Clip {i+1}: end_early >= hook_offset — skipping.")
                continue

            seg_path = _tmp()

            log_fn(f"✂️  [{i+1}/{len(clips_info)}]  hook={hook_offset}s  early={end_early}s  → {seg_start:.2f}s–{seg_start+seg_dur:.2f}s  ({seg_dur:.2f}s)  {os.path.basename(info['path'])}")

            if fg_zoom > 1.0 and src_w and src_h:
                # Convert 16:9 original → 9:16 vertical with zoomed foreground
                out_w, out_h = 1080, 1920
                BLUR = 20
                fg_base_h = int(out_w * src_h / src_w)
                if fg_base_h % 2: fg_base_h -= 1
                zoomed_h = int(fg_base_h * fg_zoom)
                if zoomed_h % 2: zoomed_h -= 1
                zoomed_w = int(zoomed_h * src_w / src_h)
                if zoomed_w % 2: zoomed_w -= 1
                fy = (out_h - zoomed_h) // 2
                cx = max(0, (zoomed_w - out_w) // 2)
                zoom_fc = (
                    f"[0:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
                    f"crop={out_w}:{out_h},boxblur={BLUR}:{BLUR}[bg];"
                    f"[0:v]scale={zoomed_w}:{zoomed_h},crop={out_w}:{zoomed_h}:{cx}:0[fg];"
                    f"[bg][fg]overlay=0:{fy}[outv]"
                )
                cmd = [
                    'ffmpeg', '-y',
                    '-ss', str(seg_start),
                    '-i', info['path'],
                    '-filter_complex', zoom_fc,
                    '-map', '[outv]', '-map', '0:a',
                    '-t', str(seg_dur),
                    '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
                    seg_path,
                ]
            else:
                cmd = [
                    'ffmpeg', '-y',
                    '-ss', str(seg_start),
                    '-i', info['path'],
                    '-t', str(seg_dur),
                    '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
                    seg_path,
                ]
            try:
                r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
                if r.returncode != 0:
                    log_fn(f"❌  Clip {i+1} extraction failed: " + r.stderr.decode(errors='replace')[-200:])
                    return False
            except subprocess.TimeoutExpired:
                log_fn(f"⚠️  Clip {i+1} extraction timed out.")
                return False
            seg_transition = info.get('transition') or transition
            seg_text       = (info.get('top_text') or '').strip() or top_text
            segments.append({'path': seg_path, 'duration': seg_dur, 'transition': seg_transition, 'seg_text': seg_text})

        if len(segments) < 2:
            log_fn("❌  Need at least 2 valid clips for a montage.")
            return False

        use_logo      = bool(logo_path and os.path.exists(logo_path))
        use_text      = bool(top_text and top_text.strip())
        has_per_clip  = any((info.get('top_text') or '').strip() for info in clips_info)
        use_text_step = use_text or has_per_clip
        use_bars      = use_logo or black_top_bar

        # Route: concat → [bars/logo] → [text] → output
        concat_out = _tmp() if (use_bars or use_text_step) else output_path

        log_fn(f"🎬  Joining {len(segments)} clips with '{transition}' transition...")
        if not _concat_segments(segments, concat_out, log_fn):
            return False

        current = concat_out

        if use_bars:
            cap2 = cv2.VideoCapture(current)
            vid_w = int(cap2.get(cv2.CAP_PROP_FRAME_WIDTH))
            vid_h = int(cap2.get(cv2.CAP_PROP_FRAME_HEIGHT))
            cap2.release()

            top_bar_bottom, bottom_bar_top = _bar_regions(vid_w, vid_h, fg_zoom)
            bar_h = vid_h - bottom_bar_top

            bars_out = _tmp() if use_text else output_path

            if use_logo and black_top_bar:
                log_fn(f"🖼️  Logo (bottom) + black top bar...")
                filter_str = (
                    f'[1:v]scale={vid_w}:{bar_h}:force_original_aspect_ratio=increase,'
                    f'crop={vid_w}:{bar_h}[logo];'
                    f'[0:v][logo]overlay=0:{bottom_bar_top}[withlogo];'
                    f'[withlogo]drawbox=x=0:y=0:w=iw:h={top_bar_bottom}:color=black:t=fill[outv]'
                )
                cmd = ['ffmpeg', '-y', '-i', current, '-i', logo_path,
                       '-filter_complex', filter_str,
                       '-map', '[outv]', '-map', '0:a',
                       '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', bars_out]
            elif use_logo:
                log_fn(f"🖼️  Filling bottom bar with logo ({vid_w}x{bar_h})...")
                filter_str = (
                    f'[1:v]scale={vid_w}:{bar_h}:force_original_aspect_ratio=increase,'
                    f'crop={vid_w}:{bar_h}[logo];'
                    f'[0:v][logo]overlay=0:{bottom_bar_top}[outv]'
                )
                cmd = ['ffmpeg', '-y', '-i', current, '-i', logo_path,
                       '-filter_complex', filter_str,
                       '-map', '[outv]', '-map', '0:a',
                       '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', bars_out]
            else:
                log_fn(f"⬛  Blacking out top bar...")
                cmd = ['ffmpeg', '-y', '-i', current,
                       '-vf', f'drawbox=x=0:y=0:w=iw:h={top_bar_bottom}:color=black:t=fill',
                       '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', bars_out]

            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
            if r.returncode != 0:
                log_fn("❌  Bar overlay failed: " + r.stderr.decode(errors='replace')[-400:])
                return False
            current = bars_out

        if use_text_step:
            if has_per_clip:
                log_fn("🎨  Burning per-clip text overlays...")
                if not _apply_per_clip_texts(current, segments, output_path, fg_zoom, log_fn, tmp_files):
                    return False
            else:
                log_fn("🎨  Burning top text...")
                if not render_with_text(current, top_text, None, output_path, log_fn=log_fn, fg_zoom=fg_zoom):
                    return False

        log_fn("✅  Montage complete.")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp_files:
            try:
                os.unlink(f)
            except Exception:
                pass


# ── Dankify ───────────────────────────────────────────────────────────────────

# Each replay pass: (top_bar_text, xfade_transition_into_this_segment)
_DANKIFY_EFFECTS = [
    # (top_text, xfade_transition_into_this_segment)
    ("HE LANDED",    "dissolve"),
    ("THAT?!?!",  "dissolve"),
]

_FFMPEG_FONT = _IMPACT.replace('\\', '/').replace('C:/', 'C\\:/')


def _run(cmd, label, log_fn):
    """Run an FFmpeg command, log on failure, return success bool."""
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
        if r.returncode != 0:
            log_fn(f"❌  {label}: " + r.stderr.decode(errors='replace')[-800:])
            return False
        return True
    except subprocess.TimeoutExpired:
        log_fn(f"⚠️  {label} timed out.")
        return False


def _extract(clip_path, ss, duration, vfilter, aspeed, out_path, label, log_fn):
    """Extract a segment with optional video filter and audio speed."""
    cmd = ['ffmpeg', '-y', '-i', clip_path,
           '-ss', str(round(ss, 3)),
           '-t',  str(round(duration, 3))]
    if vfilter:
        cmd += ['-vf', vfilter]
    if aspeed != 1.0:
        cmd += ['-af', f'atempo={aspeed}']
    cmd += ['-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', out_path]
    return _run(cmd, label, log_fn)


def render_hype_reel(clips_info, title_text, logo_path, output_path, log_fn=print, outro_music_path=None):
    """
    clips_info: list of {path, hook_offset, transition}
    Structure: clip1 hook + fade to black → title card (logo + text, fade in/out)
               → clip2..N hooks with transitions between them.
    """
    tmp_files = []
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    def _tmp(suffix='.mp4'):
        p = tempfile.NamedTemporaryFile(suffix=suffix, delete=False).name
        tmp_files.append(p)
        return p

    try:
        cap0   = cv2.VideoCapture(clips_info[0]['path'])
        reel_w = int(cap0.get(cv2.CAP_PROP_FRAME_WIDTH))
        reel_h = int(cap0.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap0.release()

        # ── 1. Extract hook segments ──────────────────────────────────────────
        segments = []
        for i, info in enumerate(clips_info):
            cap       = cv2.VideoCapture(info['path'])
            fps       = cap.get(cv2.CAP_PROP_FPS) or 30
            total_dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
            cap.release()

            hook_offset = float(info.get('hook_offset', 5.0))
            seg_start   = round(max(0.0, total_dur - hook_offset), 3)
            seg_dur     = round(min(hook_offset, total_dur), 3)
            seg         = _tmp()

            log_fn(f"✂️  [{i+1}/{len(clips_info)}] {os.path.basename(info['path'])} — last {hook_offset}s")
            if not _run([
                'ffmpeg', '-y',
                '-ss', str(seg_start), '-i', info['path'],
                '-t', str(seg_dur),
                '-vf', f'scale={reel_w}:{reel_h}',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-ar', '44100', '-ac', '2',
                '-preset', 'ultrafast', '-r', '30',
                seg,
            ], f"extract clip {i+1}", log_fn):
                return False

            segments.append({'path': seg, 'duration': seg_dur, 'transition': info.get('transition', 'flash')})

        # ── 2. Clip 1 visual trim + title card with clip 1 audio overlay ─────
        overlap_dur   = 3.0  # seconds of clip 1 audio that plays under the title card
        seg1_full     = segments[0]['path']   # keep reference before replacing
        seg1_dur      = segments[0]['duration']
        visual_dur    = round(max(0.0, seg1_dur - overlap_dur), 3)
        audio_ss      = round(max(0.0, seg1_dur - overlap_dur), 3)

        log_fn("✂️  Trimming opening clip visual...")
        seg1_visual = _tmp()
        if not _run([
            'ffmpeg', '-y', '-i', seg1_full,
            '-t', str(visual_dur),
            '-c:v', 'libx264', '-c:a', 'copy',
            '-preset', 'ultrafast', '-r', '30',
            seg1_visual,
        ], "clip 1 visual trim", log_fn):
            return False
        segments[0]['path']     = seg1_visual
        segments[0]['duration'] = visual_dur

        # ── 3. Title card: logo + text, fade in — audio from clip 1 tail ─────
        log_fn(f"🎨  Rendering title card: '{title_text}'...")
        card_dur = 3.0
        fi_dur   = 1.0
        fo_dur   = 1.0

        card_img = Image.new('RGBA', (reel_w, reel_h), (0, 0, 0, 255))
        draw     = ImageDraw.Draw(card_img)

        text_top = reel_h // 3
        if logo_path and os.path.exists(logo_path):
            try:
                logo     = Image.open(logo_path).convert('RGBA')
                max_logo_h = int(reel_h * 0.35)
                scale    = max_logo_h / logo.height
                logo_w   = int(logo.width * scale)
                logo     = logo.resize((logo_w, max_logo_h), Image.LANCZOS)
                logo_x   = (reel_w - logo_w) // 2
                logo_y   = int(reel_h * 0.18)
                card_img.paste(logo, (logo_x, logo_y), logo)
                text_top = logo_y + max_logo_h + 32
            except Exception as e:
                log_fn(f"⚠️  Logo load failed: {e}")

        _draw_bar_text(draw, title_text.upper(), reel_w, text_top, reel_h - int(reel_h * 0.08), max_size=80)

        card_png = _tmp('.png')
        card_img.save(card_png)

        fo_st     = round(card_dur - fo_dur, 3)
        title_vid = _tmp()
        if not _run([
            'ffmpeg', '-y',
            '-loop', '1', '-i', card_png,
            '-ss', str(audio_ss), '-i', seg1_full,
            '-t', str(card_dur),
            '-filter_complex', f'[0:v]scale={reel_w}:{reel_h},fade=t=in:st=0:d={fi_dur},fade=t=out:st={fo_st}:d={fo_dur}[v]',
            '-map', '[v]', '-map', '1:a',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-ar', '44100', '-ac', '2',
            '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-r', '30',
            title_vid,
        ], "title card", log_fn):
            return False

        # ── 4. Join clip 2..N with transitions ────────────────────────────────
        remaining = segments[1:]
        if len(remaining) == 0:
            rest_vid = None
        elif len(remaining) == 1:
            rest_vid = remaining[0]['path']
        else:
            rest_vid = _tmp()
            log_fn(f"🔗  Joining {len(remaining)} remaining clips...")
            if not _concat_segments(remaining, rest_vid, log_fn):
                return False

        # ── 5. Fade last clip to black (only when outro enabled) ──────────────
        if rest_vid and outro_music_path:
            cap_last  = cv2.VideoCapture(rest_vid)
            last_dur  = cap_last.get(cv2.CAP_PROP_FRAME_COUNT) / (cap_last.get(cv2.CAP_PROP_FPS) or 30)
            cap_last.release()
            fade_st   = round(max(0.0, last_dur - 1.0), 3)
            rest_faded = _tmp()
            log_fn("🎬  Fading last clip to black...")
            if not _run([
                'ffmpeg', '-y', '-i', rest_vid,
                '-filter_complex',
                f'[0:v]fade=t=out:st={fade_st}:d=1:color=black[v];'
                f'[0:a]afade=t=out:st={fade_st}:d=1[a]',
                '-map', '[v]', '-map', '[a]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
                rest_faded,
            ], "last clip fadeout", log_fn):
                return False
            rest_vid = rest_faded

        # ── 6. Outro card ─────────────────────────────────────────────────────
        outro_vid = None
        if outro_music_path and os.path.exists(outro_music_path):
            log_fn("🎤  Rendering outro card...")
            outro_dur = 8.0
            fi_dur    = 1.0
            fo_st     = outro_dur - 1.0

            outro_img = Image.new('RGBA', (reel_w, reel_h), (0, 0, 0, 255))
            odraw     = ImageDraw.Draw(outro_img)

            text_top = int(reel_h * 0.30)
            if logo_path and os.path.exists(logo_path):
                try:
                    ologo    = Image.open(logo_path).convert('RGBA')
                    logo_h   = int(reel_h * 0.18)
                    scale    = logo_h / ologo.height
                    logo_w   = int(ologo.width * scale)
                    ologo    = ologo.resize((logo_w, logo_h), Image.LANCZOS)
                    logo_x   = (reel_w - logo_w) // 2
                    logo_y   = int(reel_h * 0.04)
                    outro_img.paste(ologo, (logo_x, logo_y), ologo)
                    text_top = logo_y + logo_h + int(reel_h * 0.025)
                except Exception as e:
                    log_fn(f"⚠️  Outro logo load failed: {e}")

            # "THANKS FOR WATCHING" — bar just tall enough so BAR_PADDING never constrains
            h1_size = int(reel_h * 0.100)
            h1_bar  = h1_size + BAR_PADDING * 2 + 10
            _draw_bar_text(odraw, "THANKS FOR WATCHING", reel_w, text_top, text_top + h1_bar, h1_size)
            y = text_top + h1_bar + int(reel_h * 0.009)

            # Divider
            margin = int(reel_w * 0.06)
            odraw.line([(margin, y), (reel_w - margin, y)], fill=(255, 255, 255, 160), width=3)
            y += int(reel_h * 0.022)

            # Sub-lines — sized to fit all 4 lines comfortably on canvas
            sub_size = int(reel_h * 0.068)
            sub_bar  = sub_size + BAR_PADDING * 2 + 8
            for text in ("CLIP SUBMISSIONS WELCOME!", "SUBSCRIBE TO HELP THE CHANNEL GROW ♥", "NEW SHORTS DAILY!"):
                _draw_bar_text(odraw, text, reel_w, y, y + sub_bar, sub_size)
                y += sub_bar + int(reel_h * 0.007)

            outro_png = _tmp('.png')
            outro_img.save(outro_png)

            outro_vid = _tmp()
            if not _run([
                'ffmpeg', '-y',
                '-loop', '1', '-i', outro_png,
                '-stream_loop', '-1', '-i', outro_music_path,
                '-t', str(outro_dur),
                '-filter_complex',
                f'[0:v]scale={reel_w}:{reel_h},fade=t=in:st=0:d={fi_dur},fade=t=out:st={fo_st}:d=1[v];'
                f'[1:a]afade=t=in:st=0:d={fi_dur},afade=t=out:st={fo_st}:d=1[a]',
                '-map', '[v]', '-map', '[a]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k',
                '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-r', '30',
                outro_vid,
            ], "outro card", log_fn):
                return False

        # ── 7. Final assembly ─────────────────────────────────────────────────
        log_fn("🔗  Assembling final hype reel...")
        parts = [segments[0]['path'], title_vid]
        if rest_vid:
            parts.append(rest_vid)
        if outro_vid:
            parts.append(outro_vid)

        n_parts    = len(parts)
        input_args = []
        for p in parts:
            input_args += ['-i', p]
        filter_str = ''.join(f'[{i}:v][{i}:a]' for i in range(n_parts)) + f'concat=n={n_parts}:v=1:a=1[outv][outa]'

        if not _run([
            'ffmpeg', '-y',
        ] + input_args + [
            '-filter_complex', filter_str,
            '-map', '[outv]', '-map', '[outa]',
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ], "final assembly", log_fn):
            return False

        log_fn("✅  Hype reel complete!")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp_files:
            try:
                os.unlink(f)
            except Exception:
                pass


def render_beat_sync(clip_path, hit_times, beat_times, audio_path, output_path,
                     effect='none', flash_delay=0.0, context_before=3.0, context_after=2.0,
                     logo_path=None, black_top_bar=False, top_text='', log_fn=print):
    """Sync clip hit timestamps to audio beat timestamps, output as vertical 9:16 with outro card."""
    cap = cv2.VideoCapture(clip_path)
    src_w   = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h   = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    src_fps = int(round(cap.get(cv2.CAP_PROP_FPS) or 60))
    cap.release()

    if not src_w or not src_h:
        log_fn("❌  Could not read clip dimensions.")
        return False

    out_w = 1080
    out_h = 1920
    fg_w  = 1080
    fg_h  = int(1080 * src_h / src_w)
    fg_h  = fg_h if fg_h % 2 == 0 else fg_h - 1
    fg_y  = (out_h - fg_h) // 2

    clip_start  = max(0.0, hit_times[0] - context_before)
    audio_start = max(0.0, beat_times[0] - context_before)
    duration    = context_before + (beat_times[-1] - beat_times[0]) + context_after

    out_hit_times = [context_before + (bt - beat_times[0]) for bt in beat_times]

    log_fn(f"⚙️  Effect: {effect}  |  clip_start={clip_start:.3f}s  |  audio_start={audio_start:.3f}s  |  duration={duration:.3f}s")
    log_fn(f"🎵  Hits land at: {[f'{t:.3f}s' for t in out_hit_times]}")

    BLUR = 20
    blur_fc = (
        f"[0:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
        f"crop={out_w}:{out_h},"
        f"boxblur={BLUR}:{BLUR}[bg];"
        f"[0:v]scale={fg_w}:{fg_h}[fg];"
        f"[bg][fg]overlay=0:{fg_y}[base]"
    )

    def _bar_filter_str(in_label, out_label):
        """Build filter chain string that draws black bars + text onto in_label → out_label."""
        parts = []
        if black_top_bar:
            bar_h_bot = out_h - fg_y - fg_h
            parts.append(f"drawbox=x=0:y=0:w={out_w}:h={fg_y}:color=black:t=fill")
            parts.append(f"drawbox=x=0:y={fg_y+fg_h}:w={out_w}:h={bar_h_bot}:color=black:t=fill")
        if top_text:
            safe_text = top_text.upper().replace("'", "\\'").replace(':', '\\:')
            font_size  = max(32, fg_y // 5)
            parts.append(
                f"drawtext=fontfile='{_FFMPEG_FONT}':text='{safe_text}'"
                f":fontsize={font_size}:fontcolor=white"
                f":x=(w-text_w)/2:y=({fg_y}-text_h)/2"
                f":borderw=2:bordercolor=black"
            )
        if parts:
            return f";{in_label}" + ",".join(parts) + out_label
        return ""

    filter_complex = blur_fc

    if effect == 'flash':
        # bars → flash (flash brightens bars too, which looks correct)
        bars_str = _bar_filter_str('[base]', '[based]')
        filter_complex += bars_str
        src = '[based]' if bars_str else '[base]'
        expr = '+'.join(f'between(t,{t+flash_delay:.3f},{t+flash_delay+0.08:.3f})' for t in out_hit_times[:2])
        filter_complex += f";{src}eq=brightness=0.85:enable='{expr}'[outv]"
        vmap = '[outv]'
    elif effect == 'punch':
        # zoom the video content first, then draw bars on top so they stay fixed
        px = int(out_w * 0.075)
        py = int(out_h * 0.075)
        pw = out_w + px * 2
        ph = out_h + py * 2
        expr = '+'.join(f'between(t,{t+flash_delay:.3f},{t+flash_delay+0.10:.3f})' for t in out_hit_times[:2])
        filter_complex += (
            f";[base]split=2[base_n][base_z]"
            f";[base_z]scale={pw}:{ph},crop={out_w}:{out_h}:{px}:{py}[zoomed]"
            f";[base_n][zoomed]overlay=0:0:enable='{expr}'[punched]"
        )
        bars_str = _bar_filter_str('[punched]', '[outv]')
        filter_complex += bars_str
        vmap = '[outv]' if bars_str else '[punched]'
    else:
        bars_str = _bar_filter_str('[base]', '[outv]')
        filter_complex += bars_str
        vmap = '[outv]' if bars_str else '[base]'

    # Append video fade-out only (audio continues into the outro)
    fade_dur   = 0.5
    fade_start = max(0.0, duration - fade_dur)
    filter_complex += f";{vmap}fade=t=out:st={fade_start:.3f}:d={fade_dur}:color=black[vfinal]"

    # Where in the music track the outro picks up
    outro_audio_start = audio_start + duration

    tmp_files = []
    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        # ── 1. Render main clip to temp ───────────────────────────────────────
        log_fn("🎬  Rendering main clip...")
        main_tmp = tempfile.mktemp(suffix='.mp4')
        tmp_files.append(main_tmp)
        if not _run([
            'ffmpeg', '-y',
            '-ss', f'{clip_start:.3f}', '-i', clip_path,
            '-ss', f'{audio_start:.3f}', '-i', audio_path,
            '-filter_complex', filter_complex,
            '-map', '[vfinal]', '-map', '1:a',
            '-t', f'{duration:.3f}',
            '-r', str(src_fps),
            '-c:v', 'libx264', '-crf', '18', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '192k',
            main_tmp,
        ], 'beat sync main', log_fn):
            return False

        # ── 2. Build outro card PNG ───────────────────────────────────────────
        log_fn("🖼️  Building outro card...")
        outro_dur = 3.5
        outro_fi  = 0.5
        outro_fo  = outro_dur - 0.5

        card = Image.new('RGBA', (out_w, out_h), (0, 0, 0, 255))
        draw = ImageDraw.Draw(card)

        text_top = int(out_h * 0.52)
        if logo_path and os.path.exists(logo_path):
            try:
                lg = Image.open(logo_path).convert('RGBA')
                lg_h = int(out_h * 0.22)
                lg_w = int(lg.width * (lg_h / lg.height))
                lg   = lg.resize((lg_w, lg_h), Image.LANCZOS)
                lg_x = (out_w - lg_w) // 2
                lg_y = int(out_h * 0.34)
                card.paste(lg, (lg_x, lg_y), lg)
                text_top = lg_y + lg_h + int(out_h * 0.04)
            except Exception as e:
                log_fn(f"⚠️  Outro logo failed: {e}")

        txt   = "New Clips Daily!"
        font  = _load_font(max(28, out_w // 11))
        bbox  = draw.textbbox((0, 0), txt, font=font)
        tw    = bbox[2] - bbox[0]
        tx    = (out_w - tw) // 2
        draw.text((tx + 2, text_top + 2), txt, font=font, fill=(0, 0, 0, 180))
        draw.text((tx, text_top), txt, font=font, fill=(255, 255, 255, 255))

        outro_png = tempfile.mktemp(suffix='.png')
        tmp_files.append(outro_png)
        card.save(outro_png)

        # ── 3. Render outro PNG to video (music continues from where main left off) ──
        outro_tmp = tempfile.mktemp(suffix='.mp4')
        tmp_files.append(outro_tmp)
        if not _run([
            'ffmpeg', '-y',
            '-loop', '1', '-r', str(src_fps), '-i', outro_png,
            '-stream_loop', '-1', '-ss', f'{outro_audio_start:.3f}', '-i', audio_path,
            '-t', str(outro_dur),
            '-filter_complex',
            f'[0:v]scale={out_w}:{out_h},fade=t=in:st=0:d={outro_fi}:color=black,fade=t=out:st={outro_fo}:d=0.5:color=black[v];'
            f'[1:a]afade=t=out:st={outro_fo}:d=0.5[a]',
            '-map', '[v]', '-map', '[a]',
            '-c:v', 'libx264', '-crf', '18', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '192k',
            '-shortest',
            outro_tmp,
        ], 'outro card', log_fn):
            return False

        # ── 4. Concat main + outro → final output ─────────────────────────────
        main_sz  = os.path.getsize(main_tmp)
        outro_sz = os.path.getsize(outro_tmp)
        log_fn(f"📁  main_tmp={main_sz}b  outro_tmp={outro_sz}b")
        if main_sz == 0 or outro_sz == 0:
            log_fn("❌  A temp file is empty — aborting concat.")
            return False
        # Write a concat list file (demuxer approach — no stream-matching constraints)
        list_file = tempfile.mktemp(suffix='.txt')
        tmp_files.append(list_file)
        with open(list_file, 'w') as f:
            f.write(f"file '{main_tmp.replace(chr(92), '/')}'\n")
            f.write(f"file '{outro_tmp.replace(chr(92), '/')}'\n")

        log_fn("🔗  Assembling final video...")
        if not _run([
            'ffmpeg', '-y',
            '-f', 'concat', '-safe', '0', '-i', list_file,
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ], 'final assembly', log_fn):
            return False

        log_fn("✅  Beat sync complete!")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp_files:
            try:
                os.unlink(f)
            except Exception:
                pass


def render_fade_to_text(clip_path, hook_offset, fade_text, output_path, log_fn=print, top_text=""):
    """
    Play clip from hook_offset seconds before end → fade to black → white text fades in.
    Optional top_text is burned into the top bar of the clip segment.
    """
    cap       = cv2.VideoCapture(clip_path)
    clip_w    = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    clip_h    = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps       = cap.get(cv2.CAP_PROP_FPS) or 30
    total_dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
    cap.release()

    if not clip_w or not clip_h:
        log_fn("❌  Could not read clip dimensions.")
        return False

    hook_start     = round(max(0.0, total_dur - hook_offset), 3)
    seg_dur        = round(total_dur - hook_start, 3)
    fade_out_dur   = 1.0
    card_dur       = 3.0
    fade_in_dur    = 1.0
    fade_out_start = round(max(0.0, seg_dur - fade_out_dur), 3)

    tmp_files = []

    def _tmp(suffix='.mp4'):
        p = tempfile.NamedTemporaryFile(suffix=suffix, delete=False).name
        tmp_files.append(p)
        return p

    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        # Part 1: clip from hook_start → end with optional top text overlay + fade to black
        log_fn(f"🎬  Extracting last {hook_offset:.1f}s (from {hook_start:.1f}s) with fade to black...")
        part1 = _tmp()

        top_bar_bottom, _ = _bar_regions(clip_w, clip_h)
        ov_png = None
        if top_text:
            log_fn(f"🎨  Adding top text: '{top_text}'")
            ov = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(ov)
            _draw_bar_text(draw, top_text.upper(), clip_w, 0, top_bar_bottom)
            ov_tmp = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
            ov_tmp.close()
            ov_png = ov_tmp.name
            tmp_files.append(ov_png)
            ov.save(ov_png)
            filter_complex = (
                f"[0:v]trim=start={hook_start},setpts=PTS-STARTPTS[trimmed];"
                f"[trimmed][1:v]overlay=0:0[overlaid];"
                f"[overlaid]fade=t=out:st={fade_out_start}:d={fade_out_dur}:color=black[v];"
                f"[0:a]atrim=start={hook_start},asetpts=PTS-STARTPTS,"
                f"afade=t=out:st={fade_out_start}:d={fade_out_dur}[a]"
            )
            cmd_part1 = [
                'ffmpeg', '-y', '-i', clip_path, '-i', ov_png,
                '-filter_complex', filter_complex,
                '-map', '[v]', '-map', '[a]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
                part1,
            ]
        else:
            filter_complex = (
                f"[0:v]trim=start={hook_start},setpts=PTS-STARTPTS,"
                f"fade=t=out:st={fade_out_start}:d={fade_out_dur}:color=black[v];"
                f"[0:a]atrim=start={hook_start},asetpts=PTS-STARTPTS,"
                f"afade=t=out:st={fade_out_start}:d={fade_out_dur}[a]"
            )
            cmd_part1 = [
                'ffmpeg', '-y', '-i', clip_path,
                '-filter_complex', filter_complex,
                '-map', '[v]', '-map', '[a]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
                part1,
            ]

        if not _run(cmd_part1, "fade out", log_fn):
            return False

        # Part 2: black card with white text, fade in
        log_fn(f"🎨  Creating text card: '{fade_text}'...")
        text_png = _tmp('.png')
        img  = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 255))
        draw = ImageDraw.Draw(img)
        _draw_bar_text(draw, fade_text.upper(), clip_w, 0, clip_h, max_size=80)
        img.save(text_png)

        part2 = _tmp()
        if not _run([
            'ffmpeg', '-y',
            '-loop', '1', '-i', text_png,
            '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
            '-t', str(card_dur),
            '-vf', f'fade=t=in:st=0:d={fade_in_dur}',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
            '-pix_fmt', 'yuv420p', '-shortest', '-r', '30',
            part2,
        ], "text card", log_fn):
            return False

        # Concat
        log_fn("🔗  Joining parts...")
        concat_f = tempfile.NamedTemporaryFile(suffix='.txt', delete=False, mode='w', encoding='utf-8')
        concat_f.write(f"file '{part1}'\n")
        concat_f.write(f"file '{part2}'\n")
        concat_path = concat_f.name
        concat_f.close()
        tmp_files.append(concat_path)

        if not _run([
            'ffmpeg', '-y',
            '-f', 'concat', '-safe', '0', '-i', concat_path,
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ], "concat", log_fn):
            return False

        log_fn("✅  Fade to text complete!")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp_files:
            try:
                os.unlink(f)
            except Exception:
                pass


def render_dankify(clip_path, hook_start, output_path, log_fn=print):
    """
    Dankify sequence: hook → N replays of the same segment with varied transitions
    and "Montage Time!" burned into the top bar of each replay.
    All timestamps are seconds from the start of the vertical clip.
    """
    tmp_files = []
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    try:
        cap = cv2.VideoCapture(clip_path)
        clip_w    = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        clip_h    = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps       = cap.get(cv2.CAP_PROP_FPS) or 30
        total_dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
        cap.release()

        if not clip_w or not clip_h:
            log_fn("❌  Could not read clip dimensions.")
            return False

        hook_dur = round(total_dur - hook_start, 3)
        if hook_dur <= 0:
            log_fn("❌  hook_start must be before clip end.")
            return False

        # Top-bar geometry for per-replay text
        fg_h = int(clip_w * 9 / 16)
        fg_h = fg_h if fg_h % 2 == 0 else fg_h - 1
        fg_y = (clip_h - fg_h) // 2

        def _text_vf(text):
            safe = text.replace('\\', '\\\\').replace(':', '\\:')
            return (
                f"drawtext=fontfile='{_FFMPEG_FONT}':text='{safe}'"
                f":x=(w-tw)/2:y=({fg_y}-th)/2"
                f":fontsize=96:fontcolor=white:borderw=5:bordercolor=black"
            )

        def tmp():
            p = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False).name
            tmp_files.append(p)
            return p

        # ── 1. Hook ───────────────────────────────────────────────────────────
        log_fn("🎬  Extracting hook...")
        hook_path = tmp()
        if not _run([
            'ffmpeg', '-y',
            '-ss', str(round(hook_start, 3)), '-i', clip_path,
            '-t', str(round(hook_dur, 3)),
            '-vf', f"setpts=PTS-STARTPTS,{_text_vf('OMG!')}",
            '-af', 'asetpts=PTS-STARTPTS',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', hook_path,
        ], "hook", log_fn):
            return False

        # ── 2. Replay passes ──────────────────────────────────────────────────
        # Each entry: (path, duration, xfade_transition_into_this_seg)
        replay_segs = []
        for i, (top_text, xfade_tr) in enumerate(_DANKIFY_EFFECTS):
            log_fn(f"🎨  Replay {i+1}/{len(_DANKIFY_EFFECTS)}: {top_text}...")
            seg = tmp()
            vf = f"setpts=PTS-STARTPTS,{_text_vf(top_text)}"
            cmd = ['ffmpeg', '-y',
                   '-ss', str(round(hook_start, 3)), '-i', clip_path,
                   '-t',  str(round(hook_dur, 3)),
                   '-vf', vf, '-af', 'asetpts=PTS-STARTPTS',
                   '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', seg]
            if _run(cmd, top_text, log_fn):
                replay_segs.append((seg, hook_dur, xfade_tr))
            else:
                log_fn(f"⚠️  Skipping {top_text}.")

        if not replay_segs:
            log_fn("❌  All replays failed.")
            return False

        # ── 3. Join with varied xfade transitions ─────────────────────────────
        all_segs  = [(hook_path, hook_dur)] + [(s, d) for s, d, _ in replay_segs]
        xfade_trs = [tr for _, _, tr in replay_segs]  # transition into each replay
        n = len(all_segs)
        T = 0.5  # transition duration in seconds

        log_fn(f"🔗  Joining {n} segments...")
        inputs = []
        for seg, _ in all_segs:
            inputs += ['-i', seg]

        v_parts, a_parts = [], []
        cumulative = 0.0
        for k in range(n - 1):
            src_v = f'[{k}:v]' if k == 0 else f'[xv{k}]'
            src_a = f'[{k}:a]' if k == 0 else f'[xa{k}]'
            out_v = f'[xv{k+1}]'
            out_a = f'[xa{k+1}]'
            cumulative += all_segs[k][1]
            offset = round(max(0.0, cumulative - (k + 1) * T), 3)
            tr = xfade_trs[k]
            v_parts.append(f'{src_v}[{k+1}:v]xfade=transition={tr}:duration={T}:offset={offset}{out_v}')
            a_parts.append(f'{src_a}[{k+1}:a]acrossfade=d={T}{out_a}')

        filter_str = ';'.join(v_parts + a_parts)
        if not _run([
            'ffmpeg', '-y'] + inputs + [
            '-filter_complex', filter_str,
            '-map', f'[xv{n-1}]', '-map', f'[xa{n-1}]',
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ], "join", log_fn):
            return False

        log_fn("✅  Dankify complete!")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp_files:
            try:
                os.unlink(f)
            except Exception:
                pass


# ── Hook + Slow-Mo ────────────────────────────────────────────────────────────

def render_hook_slowmo(clip_path, hook_offset, slowmo_factor, output_path, zoom=False, above_text="", above_text_2="", slowmo_start=0.0, slowmo_end=None, transition="cut", log_fn=print):
    """Play the hook (last hook_offset seconds) at normal speed, then replay the slowmo_start→slowmo_end
    window (offsets from hook start) in slow motion. Defaults to replaying the full hook."""
    cap       = cv2.VideoCapture(clip_path)
    clip_w    = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    clip_h    = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps       = cap.get(cv2.CAP_PROP_FPS) or 30
    total_dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
    cap.release()

    if not clip_w or not clip_h:
        log_fn("❌  Could not read clip dimensions.")
        return False

    if slowmo_end is None:
        slowmo_end = hook_offset
    slowmo_start = max(0.0, min(float(slowmo_start), hook_offset))
    slowmo_end   = max(slowmo_start + 0.1, min(float(slowmo_end), hook_offset))

    hook_start = round(max(0.0, total_dur - hook_offset), 3)
    pts_factor = round(1.0 / slowmo_factor, 4)

    smo_abs_start = round(hook_start + slowmo_start, 3)
    smo_abs_end   = round(hook_start + slowmo_end,   3)

    # Zoom: scale up 1.5×, crop back to original size from center
    zoom_w = int(clip_w * 1.5) & ~1
    zoom_h = int(clip_h * 1.5) & ~1
    crop_x = (zoom_w - clip_w) // 2
    crop_y = (zoom_h - clip_h) // 2
    zoom_vf = f",scale={zoom_w}:{zoom_h},crop={clip_w}:{clip_h}:{crop_x}:{crop_y}" if zoom else ""

    tmp = []

    def _tmp_mp4():
        t = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False)
        t.close()
        tmp.append(t.name)
        return t.name

    def _run_hs(cmd, label):
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
        if r.returncode != 0:
            log_fn(f"❌  {label}: " + r.stderr.decode(errors='replace')[-400:])
            return False
        return True

    try:
        zoom_note = "  [zoom 1.5×]" if zoom else ""

        # --- Part 1: hook at normal speed ---
        log_fn(f"🎬  Hook (normal): last {hook_offset}s from {hook_start:.2f}s...{zoom_note}")
        part1 = _tmp_mp4()
        fc1 = (
            f"[0:v]trim=start={hook_start},setpts=PTS-STARTPTS{zoom_vf}[outv];"
            f"[0:a]atrim=start={hook_start},asetpts=PTS-STARTPTS[outa]"
        )
        if not _run_hs([
            'ffmpeg', '-y', '-i', clip_path,
            '-filter_complex', fc1,
            '-map', '[outv]', '-map', '[outa]',
            '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
            part1,
        ], "Hook normal"): return False

        # --- Part 2: full hook replayed, with slow-mo only in the specified zone ---
        window_dur = round(slowmo_end - slowmo_start, 3)
        log_fn(f"🐢  Replay: full hook, slowed in [{slowmo_start}s→{slowmo_end}s] at {slowmo_factor}×...{zoom_note}")

        # atempo range is [0.5, 100] — chain two filters for speeds below 0.5
        if slowmo_factor >= 0.5:
            atempo_chain = f"atempo={slowmo_factor}"
        else:
            half = round(slowmo_factor * 2, 4)
            atempo_chain = f"atempo=0.5,atempo={half}"

        replay_segs = []

        def _extract(ss, end, vf_extra, aspeed, label):
            seg = _tmp_mp4()
            replay_segs.append(seg)
            end_clause = f":end={end}" if end is not None else ""
            fc = (
                f"[0:v]trim=start={ss}{end_clause},setpts={'1' if aspeed == 1.0 else pts_factor}*(PTS-STARTPTS){vf_extra}[outv];"
                f"[0:a]atrim=start={ss}{end_clause},asetpts=PTS-STARTPTS"
                + (f",{atempo_chain}[outa]" if aspeed != 1.0 else "[outa]")
            )
            return _run_hs([
                'ffmpeg', '-y', '-i', clip_path,
                '-filter_complex', fc,
                '-map', '[outv]', '-map', '[outa]',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast', '-r', '30',
                seg,
            ], label)

        # Seg A: hook start → slowmo zone start (normal speed)
        if slowmo_start > 0.01:
            if not _extract(hook_start, smo_abs_start, zoom_vf, 1.0, "Replay A (pre-zone)"): return False

        # Seg B: slowmo zone (slow speed)
        if not _extract(smo_abs_start, smo_abs_end, zoom_vf, slowmo_factor, "Replay B (slow-mo zone)"): return False

        # Seg C: slowmo zone end → hook end (normal speed)
        if (hook_offset - slowmo_end) > 0.01:
            if not _extract(smo_abs_end, None, zoom_vf, 1.0, "Replay C (post-zone)"): return False

        # Concat replay segments into part2
        if len(replay_segs) == 1:
            part2 = replay_segs[0]
        else:
            part2 = _tmp_mp4()
            concat_r = tempfile.NamedTemporaryFile(suffix='.txt', delete=False, mode='w', encoding='utf-8')
            for s in replay_segs:
                concat_r.write(f"file '{s}'\n")
            concat_r_path = concat_r.name
            concat_r.close()
            tmp.append(concat_r_path)
            if not _run_hs([
                'ffmpeg', '-y',
                '-f', 'concat', '-safe', '0', '-i', concat_r_path,
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
                part2,
            ], "Replay concat"): return False

        # --- Bake captions into each part individually ---
        def _bake_text(src, text, label):
            top_bar_bottom, _ = _bar_regions(clip_w, clip_h)
            ov = Image.new('RGBA', (clip_w, clip_h), (0, 0, 0, 0))
            _draw_bar_text(ImageDraw.Draw(ov), text.upper(), clip_w, 0, top_bar_bottom)
            png = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
            ov.save(png.name); png.close(); tmp.append(png.name)
            out = _tmp_mp4()
            ok = _run_hs([
                'ffmpeg', '-y', '-i', src, '-i', png.name,
                '-filter_complex', '[0:v][1:v]overlay=0:0[outv]',
                '-map', '[outv]', '-map', '0:a',
                '-c:v', 'libx264', '-c:a', 'aac', '-b:a', '320k', '-preset', 'ultrafast',
                out,
            ], label)
            return out if ok else None

        if above_text:
            log_fn("🎨  Part 1 caption...")
            result = _bake_text(part1, above_text, "Part1 text")
            if result is None: return False
            part1 = result

        if above_text_2:
            log_fn("🎨  Part 2 caption...")
            result = _bake_text(part2, above_text_2, "Part2 text")
            if result is None: return False
            part2 = result

        # --- Join part1 + part2 with optional xfade transition ---
        XFADE_DUR = 0.3
        use_xfade = transition not in ('cut', 'none', '', None)

        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        if use_xfade:
            xfade_type = _XFADE_MAP.get(transition, transition)
            cap_p1 = cv2.VideoCapture(part1)
            p1_dur = cap_p1.get(cv2.CAP_PROP_FRAME_COUNT) / (cap_p1.get(cv2.CAP_PROP_FPS) or 30)
            cap_p1.release()
            xfade_offset = round(max(0.0, p1_dur - XFADE_DUR), 3)
            log_fn(f"✨  Transition ({xfade_type}, {XFADE_DUR}s) at {xfade_offset:.3f}s...")
            fc = (
                f"[0:v][1:v]xfade=transition={xfade_type}:duration={XFADE_DUR}:offset={xfade_offset}[outv];"
                f"[0:a][1:a]acrossfade=d={XFADE_DUR}[xa]"
            )
            join_cmd = ['ffmpeg', '-y', '-i', part1, '-i', part2,
                        '-filter_complex', fc, '-map', '[outv]', '-map', '[xa]']
        else:
            log_fn("🔗  Joining hook + slow-mo...")
            concat_f = tempfile.NamedTemporaryFile(suffix='.txt', delete=False, mode='w', encoding='utf-8')
            concat_f.write(f"file '{part1}'\n")
            concat_f.write(f"file '{part2}'\n")
            concat_path = concat_f.name
            concat_f.close()
            tmp.append(concat_path)
            join_cmd = ['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', concat_path]

        if not _run_hs(join_cmd + [
            '-c:v', 'libx264', '-crf', '18',
            '-profile:v', 'high', '-level:v', '4.2',
            '-g', '30', '-keyint_min', '30',
            '-preset', 'slow', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '384k', '-ar', '48000',
            '-movflags', '+faststart',
            output_path,
        ], "Final encode"): return False

        log_fn("✅  Hook + slow-mo ready!")
        return True

    except Exception as e:
        log_fn(f"❌  {e}")
        return False
    finally:
        for f in tmp:
            try:
                os.unlink(f)
            except Exception:
                pass


def render_segment_frames(clip_path, output_dir, count=10, start=0.0, end=None, log_fn=print):
    """Extract `count` full-res PNG stills spread evenly from `start` to `end` (defaults to the whole clip)."""
    cap = cv2.VideoCapture(clip_path)
    fps = cap.get(cv2.CAP_PROP_FPS)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    if not fps or not total_frames:
        log_fn("❌  Could not read clip duration.")
        return []

    duration = total_frames / fps
    # Stop one frame short of the end — seeking to exactly `duration` yields no frame
    last_t = min(end if end is not None else duration, duration - 1.0 / fps)
    start  = max(0.0, min(start, last_t))
    step   = (last_t - start) / (count - 1) if count > 1 else 0.0

    os.makedirs(output_dir, exist_ok=True)
    log_fn(f"🖼️  Extracting {count} frames from {start:.2f}s to {last_t:.2f}s...")

    frames = []
    for i in range(count):
        t        = round(start + i * step, 3)
        out_name = f"frame_{i + 1:02d}_{t:.2f}s.png"
        out_path = os.path.join(output_dir, out_name)
        r = subprocess.run([
            'ffmpeg', '-y', '-ss', str(t), '-i', clip_path,
            '-frames:v', '1', out_path,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT)
        if r.returncode != 0 or not os.path.exists(out_path):
            log_fn(f"❌  Frame {i + 1} @ {t:.2f}s: " + r.stderr.decode(errors='replace')[-400:])
            return []
        log_fn(f"  ✓ Frame {i + 1}/{count} @ {t:.2f}s")
        frames.append(out_name)

    log_fn("✅  Segment frames ready!")
    return frames
