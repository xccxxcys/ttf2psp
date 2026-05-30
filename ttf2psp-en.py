#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import sys
try:
    from PIL import Image, ImageFont, ImageDraw
except ImportError:
    print("Error: Pillow library is required. Please run: pip install pillow")
    sys.exit(1)
try:
    from fontTools.ttLib import TTFont
except ImportError:
    print("Error: fonttools library is required. Please run: pip install fonttools")
    sys.exit(1)

import json, uuid, base64, zipfile, tempfile, os, argparse
from io import BytesIO


# ───────────────── Utility Functions ─────────────────

def get_supported_chars(ttf_path, char_list):
    """Return the list of characters supported by the font (filtering out unsupported ones)."""
    try:
        font = TTFont(ttf_path)
        cmap = font.getBestCmap()
        font.close()
        all_chars = {chr(code) for code in cmap.keys()
                     if chr(code).isprintable() or chr(code) == ' '}
    except:
        all_chars = set()
    if char_list:
        return [c for c in char_list if c in all_chars]
    return sorted(c for c in all_chars if c.isprintable() or c == ' ')


def get_metrics(font):
    """Get font metrics (ascent, descent)."""
    try:
        return font.getmetrics()
    except:
        bbox = font.getbbox("Ay")
        if bbox:
            ascent = -bbox[1]
            descent = bbox[3] - bbox[1] - ascent
            return ascent, descent
        return font.size, font.size // 4


def to_pixel_alpha(img):
    """Binarize the alpha channel: alpha > 128 -> 255, else 0."""
    alpha = img.split()[3].point(lambda p: 255 if p > 128 else 0, mode='L')
    return Image.merge('RGBA', (Image.new('L', img.size, 0),) * 3 + (alpha,))


def image_to_base64(img):
    """Convert a PIL image to a base64-encoded PNG string."""
    buf = BytesIO()
    img.save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


def create_frame(name, b64):
    """Create a frame data structure for Pixel Studio."""
    history = {"Actions": [], "Index": 0, "_source": b64}
    layer = {
        "Id": str(uuid.uuid4()), "Name": name, "Transparency": 1.0,
        "Hidden": False, "Linked": False, "Outline": 0, "Lock": 0,
        "Sx": 0, "Sy": 0, "Version": 1,
        "_historyJson": json.dumps(history, separators=(',', ':'))
    }
    return {
        "Id": str(uuid.uuid4()), "Delay": 0.3,
        "Layers": [layer],
        "LayerGroups": [], "ActiveLayerIndex": 0
    }


# ───────────────── Character Rendering ─────────────────

def render_char(ch, font_path, font_size, pixel_mode, normalize,
                fix_case, case_height, target_width=None):
    """Render a single character, return (PIL.Image, baseline)."""
    font = ImageFont.truetype(font_path, font_size)
    bbox = font.getbbox(ch)
    if not bbox:
        return None, None
    width = bbox[2] - bbox[0]
    if width <= 0:
        return None, None

    # ── Non-normalized mode: exact crop, baseline treated as image height (simplified) ──
    if not normalize:
        height = bbox[3] - bbox[1]
        img = Image.new('RGBA', (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.text((-bbox[0], -bbox[1]), ch, font=font, fill=(0, 0, 0, 255))
        if pixel_mode:
            img = to_pixel_alpha(img)
        if target_width and img.width != target_width:
            new_img = Image.new('RGBA', (target_width, img.height), (0, 0, 0, 0))
            new_img.paste(img, (0, 0))
            img = new_img
        return img, height

    # ── Normalized mode: use ascent/descent to align baseline ──
    ascent, descent = get_metrics(font)
    base_h = ascent + descent
    crop_h = bbox[3] - bbox[1]
    cropped = Image.new('RGBA', (width, crop_h), (0, 0, 0, 0))
    draw_c = ImageDraw.Draw(cropped)
    draw_c.text((-bbox[0], -bbox[1]), ch, font=font, fill=(0, 0, 0, 255))

    # Uppercase stretching
    if fix_case and ch.isupper():
        target_h = case_height
        if target_h and target_h != crop_h:
            scale = target_h / crop_h
            new_width = int(width * scale)
            scaled = cropped.resize((new_width, target_h), Image.NEAREST)
            canvas = Image.new('RGBA', (new_width, base_h), (0, 0, 0, 0))
            base_y_in_scaled = -bbox[1] * scale
            y_off = int(ascent - base_y_in_scaled)
            y_off = max(0, min(y_off, base_h - target_h))
            canvas.paste(scaled, (0, y_off), scaled)
            img = canvas
            if pixel_mode:
                img = to_pixel_alpha(img)
            if target_width and img.width != target_width:
                new_img = Image.new('RGBA', (target_width, img.height), (0, 0, 0, 0))
                new_img.paste(img, (0, 0))
                img = new_img
            return img, ascent

    # Regular character
    total_h = base_h
    canvas = Image.new('RGBA', (width, total_h), (0, 0, 0, 0))
    y_off = ascent + bbox[1]
    y_off = max(0, min(y_off, total_h - crop_h))
    canvas.paste(cropped, (0, y_off), cropped)
    img = canvas

    if pixel_mode:
        img = to_pixel_alpha(img)
    if target_width and img.width != target_width:
        new_img = Image.new('RGBA', (target_width, img.height), (0, 0, 0, 0))
        new_img.paste(img, (0, 0))
        img = new_img

    return img, ascent


# ───────────────── Argument Parsing ─────────────────

def parse_fix_height(arg):
    """Parse the --fix-height parameter, return (fix_case, case_height)."""
    parts = arg.split(',')
    case_part = parts[0].strip() if parts else ''
    fix_case = False
    case_height = None
    if case_part:
        if case_part.lower() == 'auto':
            fix_case = True
        elif case_part.isdigit():
            v = int(case_part)
            if 4 <= v <= 64:
                fix_case = True
                case_height = v
    return fix_case, case_height


def parse_shifts(arg):
    """Parse the --shift parameter, return a {char: offset} dict. Supports batch like 'gjpqy:5'."""
    if not arg:
        return {}
    shifts = {}
    for item in arg.split(','):
        if ':' in item:
            key, val = item.split(':', 1)
            try:
                offset = int(val.strip())
            except ValueError:
                print(f"Warning: invalid offset value '{item}', ignored")
                continue
            key = key.strip()
            if len(key) == 1:
                shifts[key] = offset
            else:
                for ch in key:
                    shifts[ch] = offset
        else:
            print(f"Warning: invalid format '{item}', expected 'char:offset'")
    return shifts


# ───────────────── ZIP Packaging ─────────────────

def generate_zip(images, out_path, font_name, max_size, crop=False, shifts=None):
    """Package all character frames into a PSP font ZIP file."""
    if not images:
        return False
    if shifts is None:
        shifts = {}

    # 1. Crop top transparent area
    if crop:
        print("Cropping top transparent area...")
        cropped = []
        for name, img, bl in images:
            bbox = img.getbbox()
            if bbox:
                top_cut = bbox[1]
                if top_cut > 0:
                    old_h = img.height
                    img = img.crop((0, top_cut, img.width, img.height))
                    new_bl = bl - top_cut
                    print(f"  '{name}': removed top {top_cut}px, height {old_h}→{img.height}, baseline {new_bl}")
                else:
                    new_bl = bl
                    print(f"  '{name}': top already clear")
            else:
                img = Image.new('RGBA', (1, 1), (0, 0, 0, 0))
                new_bl = 0
                print(f"  '{name}': fully transparent, placeholder")
            cropped.append((name, img, new_bl))
        images = cropped

    # 2. Calculate final canvas size (considering user shifts)
    baselines = [bl for _, _, bl in images]
    target_bl = max(baselines)
    max_bottom = 0
    for name, img, bl in images:
        user_shift = shifts.get(name, 0)
        y_off = target_bl - bl + user_shift
        bottom = y_off + img.height
        if bottom > max_bottom:
            max_bottom = bottom
    final_h = max(max_bottom, max(img.height for _, img, _ in images))
    final_w = max(img.width for _, img, _ in images)

    # 3. Optional scaling
    if max_size and max(final_w, final_h) > max_size:
        scale = max_size / max(final_w, final_h)
        final_w = int(final_w * scale)
        final_h = int(final_h * scale)
        target_bl = int(target_bl * scale)
        new_images = []
        for name, img, bl in images:
            new_w = int(img.width * scale)
            new_h = int(img.height * scale)
            resized = img.resize((new_w, new_h), Image.NEAREST)
            new_images.append((name, resized, int(bl * scale)))
        images = new_images

    print(f"Final canvas {final_w}×{final_h}, baseline {target_bl}")

    # 4. Generate frames (left-aligned + baseline aligned + user offset)
    final_frames = []
    for name, img, bl in images:
        canvas = Image.new('RGBA', (final_w, final_h), (0, 0, 0, 0))
        y_off = target_bl - bl + shifts.get(name, 0)
        canvas.paste(img, (0, y_off))   # left-aligned, y_off can be positive or negative
        final_frames.append((name, canvas))

    # 5. Space placeholder frame
    existing_names = {n for n, _ in final_frames}
    if " " not in existing_names and "SPACE" not in existing_names:
        space_img = Image.new('RGBA', (final_w, final_h), (0, 0, 0, 0))
        final_frames.insert(0, (" ", space_img))

    # 6. Preview image
    preview = Image.new('RGBA', (final_w * len(final_frames), final_h), (255, 255, 255, 255))
    for i, (_, img) in enumerate(final_frames):
        preview.paste(img, (i * final_w, 0))
    preview.save("debug_all_chars.png")
    print("Preview saved as debug_all_chars.png")

    # 7. Encode frames
    frames = [create_frame(name, image_to_base64(img)) for name, img in final_frames]

    # 8. PSP data structure (v2)
    data = {
        "Version": 2,
        "Id": str(uuid.uuid4()),
        "Name": font_name,
        "Width": final_w,
        "Height": final_h,
        "Type": 2,
        "Clips": [{
            "Name": "Untitled",
            "Frames": frames,
            "LayerGroups": [],
            "ActiveLayerIndex": 0
        }],
        "Background": False,
        "BackgroundColor": {"r": 0, "g": 0, "b": 0, "a": 0},
        "TileMode": False,
        "TileFade": 50,
        "ActiveClipIndex": 0
    }
    json_str = json.dumps(data, separators=(',', ':'))
    with tempfile.NamedTemporaryFile(mode='w', suffix='.psp', delete=False,
                                     encoding='utf-8') as tmp:
        tmp.write(json_str)
        tmp_path = tmp.name

    out_path = out_path if out_path.lower().endswith('.zip') else out_path + '.zip'
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.write(tmp_path, f"{font_name}.psp")
    os.unlink(tmp_path)

    print(f"Success: {out_path}, size {final_w}×{final_h}, {len(frames)} characters")
    return True


# ───────────────── Main Process ─────────────────

def ttf_to_psp(ttf_path, out_zip, font_size=48, font_name="Custom Font",
               charset="ascii", char_list_file=None, pixel_mode=False,
               normalize=True, max_size=None, fix_height=None,
               crop=False, shifts=None, fixed_width=None):
    """Main conversion function."""
    if not os.path.isfile(ttf_path):
        print(f"Font file not found: {ttf_path}")
        return

    # Parse uppercase stretching parameters
    fix_case = case_height = None
    if fix_height:
        fix_case, case_height = parse_fix_height(fix_height)

    # Build character list
    if char_list_file:
        with open(char_list_file, 'r', encoding='utf-8') as f:
            chars = [line.strip() for line in f if line.strip()]
    elif charset == "ascii":
        chars = list('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 '
                     '!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~')
    else:
        chars = list('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789')
    if len(chars) > 5000:
        chars = chars[:5000]  # Limit to 5000 characters to avoid excessive processing

    supported = get_supported_chars(ttf_path, chars)
    if not supported:
        print("No supported characters found")
        return

    # Auto-detect uppercase height
    effective_case_height = case_height
    if fix_case and effective_case_height is None:
        try:
            font = ImageFont.truetype(ttf_path, font_size)
            max_h = 0
            for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                bb = font.getbbox(c)
                if bb:
                    max_h = max(max_h, bb[3] - bb[1])
            effective_case_height = max(4, min(64, max_h))
            print(f"Auto-detected uppercase height: {effective_case_height}")
        except:
            effective_case_height = font_size

    # Fixed-width preprocessing
    target_width = None
    if fixed_width == 'auto':
        temp_imgs = []
        for ch in supported[:50]:   # Sample first 50 for speed
            img, _ = render_char(ch, ttf_path, font_size, pixel_mode, normalize,
                                 False, None)
            if img:
                temp_imgs.append(img)
        target_width = max(img.width for img in temp_imgs) if temp_imgs else 1
        print(f"Auto fixed width: {target_width} px")
    elif isinstance(fixed_width, int) and fixed_width > 0:
        target_width = fixed_width
        print(f"Manual fixed width: {target_width} px")

    # Render all characters
    print(f"Rendering {len(supported)} characters, font size {font_size}...")
    images = []
    for i, ch in enumerate(supported, 1):
        print(f"\r[{i}/{len(supported)}] {ch}", end='', flush=True)
        img, baseline = render_char(ch, ttf_path, font_size, pixel_mode, normalize,
                                    fix_case, effective_case_height, target_width)
        if img:
            images.append((ch, img, baseline))
        else:
            print(f"\n  Warning: '{ch}' rendering failed, skipped")
    print()

    if not images:
        print("No characters were rendered successfully")
        return

    generate_zip(images, out_zip, font_name, max_size, crop=crop, shifts=shifts)


# ───────────────── Command Line Interface ─────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TTF to PSP Pixel Font Converter")
    parser.add_argument('ttf_file', help='Input TTF font file')
    parser.add_argument('output_zip', help='Output ZIP file')
    parser.add_argument('--font-size', type=int, default=48, help='Font size for rendering (default 48)')
    parser.add_argument('--font-name', default='Custom Font', help='Font name displayed in Pixel Studio')
    parser.add_argument('--charset', choices=['ascii', 'none'], default='ascii',
                        help='Character set mode (default ascii)')
    parser.add_argument('--char-list', help='Custom character list file (one character per line), can be used for Chinese')
    parser.add_argument('--pixel-mode', action='store_true', help='Enable pixel mode (no anti-aliasing)')
    parser.add_argument('--no-normalize', action='store_false', dest='normalize',
                        help='Disable baseline alignment (exact cropping mode)')
    parser.add_argument('--fix-height', help='Uppercase stretching: auto for auto-detect, or specify height e.g. 48')
    parser.add_argument('--shift', type=str, help='Vertical shift for characters, e.g. "gjpqy:5,j:-3"')
    parser.add_argument('--max-size', type=int, help='Force scale canvas to max side length')
    parser.add_argument('--crop', action='store_true', help='Crop top transparent area')
    parser.add_argument('--fixed-width', type=str, default=None,
                        help='"auto" to auto-detect max width, or a specific pixel value to make all characters equal width (left-aligned)')
    args = parser.parse_args()

    # Parse shifts
    shifts = parse_shifts(args.shift)

    # Parse fixed_width
    fixed_width_val = None
    if args.fixed_width:
        if args.fixed_width.lower() == 'auto':
            fixed_width_val = 'auto'
        else:
            try:
                fixed_width_val = int(args.fixed_width)
            except ValueError:
                print("Error: --fixed-width must be 'auto' or an integer")
                sys.exit(1)

    ttf_to_psp(args.ttf_file, args.output_zip, args.font_size, args.font_name,
               args.charset, args.char_list, args.pixel_mode,
               args.normalize, args.max_size, args.fix_height,
               crop=args.crop, shifts=shifts, fixed_width=fixed_width_val)